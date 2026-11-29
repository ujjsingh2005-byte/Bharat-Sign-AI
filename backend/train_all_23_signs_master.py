"""Train and evaluate the RF on separate recordings. Write candidates to a dedicated directory."""
import os
import argparse
import hashlib
import glob
import json
import time
import shutil
import joblib
import numpy as np
import pandas as pd
from datetime import datetime
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import classification_report, confusion_matrix
from sklearn.model_selection import train_test_split

BACKEND_DIR = os.path.abspath(os.path.dirname(__file__))
ROOT_DIR = os.path.abspath(os.path.join(BACKEND_DIR, ".."))
RECORDINGS_BASE = os.path.join(BACKEND_DIR, "data", "isl_recordings")
ALL_23_SIGNS = [
    "ALIVE",
    "BEAUTIFUL",
    "BLIND",
    "CLEAN",
    "DEAD",
    "DEAF",
    "DIRTY",
    "FAST",
    "HAPPY",
    "HEAVY",
    "HELLO",
    "LARGE",
    "LOUD",
    "NAMASTE",
    "NARROW",
    "QUIET",
    "SAD",
    "SHALLOW",
    "SLOW",
    "SMALL",
    "STRONG",
    "UGLY",
    "WEAK",
]

def build_dataset():
    feature_names = [f"{coord}_{i}" for i in range(21) for coord in ["x", "y", "z"]]
    X = []
    y = []
    test_X, test_y = [], []
    split_manifest = {}

    print("\n[STEP 1/5] Assembling augmented dataset across all 23 signs...")
    for sign in ALL_23_SIGNS:
        sign_dir = os.path.join(RECORDINGS_BASE, sign)
        if not os.path.exists(sign_dir):
            raise ValueError(f"Missing recordings for {sign}")

        files = sorted(glob.glob(os.path.join(sign_dir, "*.json")))
        recordings = []
        seen_clips = set()
        for fpath in files:
            with open(fpath, encoding="utf-8") as f:
                rec = json.load(f)
            hand_frames = [frame.get("hands", []) for frame in rec.get("frames", [])]
            fingerprint = hashlib.sha256(json.dumps(hand_frames, sort_keys=True).encode()).digest()
            if fingerprint in seen_clips:
                continue
            seen_clips.add(fingerprint)
            source = rec.get("source_video") or os.path.basename(fpath)
            recordings.append((source, rec))
        sources = sorted({source for source, _ in recordings})
        train_sources, test_sources = sources, []
        if len(sources) >= 2:
            train_sources, test_sources = train_test_split(sources, test_size=0.15, random_state=42)
        split_manifest[sign] = {"train": train_sources, "test": test_sources}
        count = 0
        for source, rec in recordings:
            frames = rec.get("frames", [])
            for fr in frames:
                hands = fr.get("hands", [])
                if not hands:
                    continue

                for h in hands:
                    if len(h) < 21:
                        continue
                    # Reject idle/resting wrist position
                    wrist_y = h[0].get("y", 0.0)
                    if wrist_y > 0.86:
                        continue

                    base_pts = [(pt.get("x", 0.0), pt.get("y", 0.0), pt.get("z", 0.0)) for pt in h]
                    base_vec = []
                    for x, y_val, z in base_pts:
                        base_vec.extend([x, y_val, z])
                    if source in test_sources:
                        test_X.append(base_vec)
                        test_y.append(sign)
                        continue
                    X.append(base_vec)
                    y.append(sign)
                    count += 1

                    # 1. Mirrored (horizontal flip)
                    mir_vec = []
                    for x, y_val, z in base_pts:
                        mir_vec.extend([1.0 - x, y_val, z])
                    X.append(mir_vec)
                    y.append(sign)
                    count += 1

                    # 2. Scale augmentation around hand centroid
                    xs = [p[0] for p in base_pts]
                    ys = [p[1] for p in base_pts]
                    cx = sum(xs) / 21.0
                    cy = sum(ys) / 21.0

                    scale_factors = [0.96, 1.04]
                    if sign in ("HELLO", "NAMASTE"):
                        scale_factors = [0.92, 0.96, 1.04, 1.08]

                    for s_factor in scale_factors:
                        scale_vec = []
                        for x, y_val, z in base_pts:
                            nx = cx + (x - cx) * s_factor
                            ny = cy + (y_val - cy) * s_factor
                            scale_vec.extend([nx, ny, z])
                        X.append(scale_vec)
                        y.append(sign)
                        count += 1

                        scale_mir_vec = []
                        for x, y_val, z in base_pts:
                            nx = 1.0 - (cx + (x - cx) * s_factor)
                            ny = cy + (y_val - cy) * s_factor
                            scale_mir_vec.extend([nx, ny, z])
                        X.append(scale_mir_vec)
                        y.append(sign)
                        count += 1

                    # 3. Translation jitter for greetings
                    if sign in ("HELLO", "NAMASTE"):
                        for dx, dy in [(-0.02, -0.015), (0.02, 0.015), (-0.015, 0.02), (0.015, -0.02)]:
                            jit_vec = []
                            for x, y_val, z in base_pts:
                                jit_vec.extend([x + dx, y_val + dy, z])
                            X.append(jit_vec)
                            y.append(sign)
                            count += 1

                            jit_mir_vec = []
                            for x, y_val, z in base_pts:
                                jit_mir_vec.extend([1.0 - (x + dx), y_val + dy, z])
                            X.append(jit_mir_vec)
                            y.append(sign)
                            count += 1

        print(f"  {sign:12s}: {len(files):2d} files -> {count:5d} augmented instances")

    X = np.array(X, dtype=np.float32)
    y = np.array(y)
    print(f"\n[DATASET SUMMARY] Total: {len(X)} instances across {len(set(y))} classes: {sorted(list(set(y)))}")
    if not test_y or set(y) != set(ALL_23_SIGNS):
        raise ValueError("At least one sign has no usable train or test frames")
    return X, y, test_X, test_y, feature_names, split_manifest


def train_and_evaluate(X, y_train, test_X, y_test, feature_names):
    X_train = pd.DataFrame(X, columns=feature_names)
    X_test = pd.DataFrame(test_X, columns=feature_names)
    print(f"  Train samples: {len(X_train)} | Test samples: {len(X_test)}")

    print("\n[STEP 3/5] Training Balanced RandomForestClassifier (300 estimators, max_depth=32)...")
    clf = RandomForestClassifier(
        n_estimators=300,
        max_depth=32,
        min_samples_split=2,
        class_weight="balanced",
        random_state=42,
        n_jobs=-1,
    )

    t0 = time.time()
    clf.fit(X_train, y_train)
    fit_time = time.time() - t0
    print(f"  Fitting completed in {fit_time:.2f} seconds.")

    clf.feature_names_in_ = np.array(feature_names, dtype=object)

    y_pred = clf.predict(X_test)
    test_acc = float(np.mean(y_pred == y_test) * 100.0)
    print(f"\n=== OVERALL TEST ACCURACY: {test_acc:.2f}% ===")

    rep = classification_report(y_test, y_pred, output_dict=True)
    print("\nPer-Class Classification Report:")
    print(f"{'Class':12s} | {'Precision':>10s} | {'Recall':>10s} | {'F1-Score':>10s} | {'Support':>8s}")
    print("-" * 62)
    for sign in ALL_23_SIGNS:
        if sign in rep:
            p = float(rep[sign]["precision"]) * 100.0
            r = float(rep[sign]["recall"]) * 100.0
            f1 = float(rep[sign]["f1-score"]) * 100.0
            s = int(rep[sign]["support"])
            print(f"{sign:12s} | {p:9.2f}% | {r:9.2f}% | {f1:9.2f}% | {s:8d}")

    cm = confusion_matrix(y_test, y_pred, labels=ALL_23_SIGNS)
    np.fill_diagonal(cm, 0)
    misclassified = int(np.sum(cm))
    print(f"\nTotal test misclassifications: {misclassified} out of {len(y_test)}")

    return clf, rep, test_acc


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, help="New directory for this candidate and its report")
    args = parser.parse_args()
    X, y, test_X, test_y, names, manifest = build_dataset()
    clf, report, accuracy = train_and_evaluate(X, y, test_X, test_y, names)
    os.makedirs(args.output_dir, exist_ok=False)
    joblib.dump(clf, os.path.join(args.output_dir, "bharat_sign_ai_model.pkl"), compress=3)
    with open(os.path.join(args.output_dir, "evaluation.json"), "w", encoding="utf-8") as f:
        json.dump({"split": manifest, "evaluation_unit": "original hand frame from held-out recordings",
                   "untested_signs": sorted(set(y) - set(test_y)), "accuracy_percent": accuracy, "report": report}, f, indent=2)
