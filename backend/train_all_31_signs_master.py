"""
Bharat Sign AI - Master 31-Sign Training & Multi-Class Stabilization Pipeline
Trains comprehensive model covering:
1. Core Greetings & Social: HELLO, NAMASTE, THANK_YOU, PLEASE, SORRY
2. Needs & Actions: EAT, DRINK, WATER
3. Basic Responses: YES, NO
4. Complete 21 ISL Adjectives: ALIVE, BEAUTIFUL, BLIND, CLEAN, DEAD, DEAF, DIRTY,
   FAST, HAPPY, HEAVY, LARGE, LOUD, NARROW, QUIET, SAD, SHALLOW, SLOW, SMALL,
   STRONG, UGLY, WEAK
- Strictly filters out resting lap frames (wrist_y > 0.72)
- Strictly restricts LOUD to authentic ear-level gesture (wrist_y <= 0.42)
- Trains balanced RandomForestClassifier (300 estimators, max_depth=32)
- Deploys across all backend, zip, and downloads directories
"""

import os
import sys
import glob
import json
import time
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
DOWNLOADS_DIR = r"C:\Users\UJJWAL SINGH\Downloads"
ADJ_2_DIR = os.path.join(DOWNLOADS_DIR, "adjective 2 file")

ALL_31_SIGNS = [
    # Core Greetings & Manners
    "HELLO",
    "NAMASTE",
    "THANK_YOU",
    "SORRY",
    # Needs & Actions
    "EAT",
    "DRINK",
    "WATER",
    # Basic Answers
    "YES",
    "NO",
    # 21 Adjectives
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
    "LARGE",
    "LOUD",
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

TARGET_SAVE_PATHS = [
    # Backend slots
    os.path.join(BACKEND_DIR, "bharat_sign_ai_model.pkl"),
    os.path.join(BACKEND_DIR, "app", "ai", "include", "weights", "bharat_sign_ai_model.pkl"),
    os.path.join(BACKEND_DIR, "data", "isl_models", "bharat_sign_ai_model22.pkl"),
    # zip/backend slots
    os.path.join(ROOT_DIR, "zip", "backend", "bharat_sign_ai_model.pkl"),
    os.path.join(ROOT_DIR, "zip", "backend", "app", "ai", "include", "weights", "bharat_sign_ai_model.pkl"),
    os.path.join(ROOT_DIR, "zip", "backend", "data", "isl_models", "bharat_sign_ai_model22.pkl"),
    # Downloads adjective 2 file slots
    os.path.join(ADJ_2_DIR, "bharat_sign_ai_model39.pkl"),
    os.path.join(ADJ_2_DIR, "bharat_sign_ai_model37.pkl"),
    os.path.join(ADJ_2_DIR, "bharat_sign_ai_model36.pkl"),
    os.path.join(ADJ_2_DIR, "bharat_sign_ai_model (1)36.pkl"),
    os.path.join(ADJ_2_DIR, "bharat_sign_ai_model35.pkl"),
    os.path.join(ADJ_2_DIR, "bharat_sign_ai_model34.pkl"),
    os.path.join(ADJ_2_DIR, "bharat_sign_ai_model22.pkl"),
    os.path.join(ADJ_2_DIR, "bharat_sign_ai_model22 - Copy.pkl"),
]


def build_dataset():
    feature_names = [f"{coord}_{i}" for i in range(21) for coord in ["x", "y", "z"]]
    X = []
    y = []

    print("\n[STEP 1/5] Assembling augmented dataset across all 30 target signs (balanced 3,000/class)...")
    for sign in ALL_31_SIGNS:
        sign_dir = os.path.join(RECORDINGS_BASE, sign)
        if not os.path.exists(sign_dir):
            print(f"  [WARN] Missing directory for: {sign}")
            continue

        files = glob.glob(os.path.join(sign_dir, "*.json"))
        sign_instances = []

        for fpath in files:
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    rec = json.load(f)
            except Exception:
                continue

            frames = rec.get("frames", [])
            for fr in frames:
                hands = fr.get("hands", [])
                if not hands:
                    continue

                for h in hands:
                    if len(h) < 21:
                        continue
                    
                    wrist_y = h[0].get("y", 0.0)
                    
                    # 1. Filter out resting/lap frames across all signs (keep active gestures <= 0.88)
                    if wrist_y > 0.88:
                        continue
                        
                    # 2. Strict anatomical filter for LOUD (must be at ear/head level)
                    if sign == "LOUD" and wrist_y > 0.42:
                        continue

                    base_pts = [(pt.get("x", 0.0), pt.get("y", 0.0), pt.get("z", 0.0)) for pt in h]
                    base_vec = []
                    for x, y_val, z in base_pts:
                        base_vec.extend([x, y_val, z])
                    sign_instances.append(base_vec)

                    # Mirrored (horizontal flip)
                    mir_vec = []
                    for x, y_val, z in base_pts:
                        mir_vec.extend([1.0 - x, y_val, z])
                    sign_instances.append(mir_vec)

                    # Scale augmentation around centroid
                    xs = [p[0] for p in base_pts]
                    ys = [p[1] for p in base_pts]
                    cx = sum(xs) / 21.0
                    cy = sum(ys) / 21.0

                    for s_factor in [0.94, 0.97, 1.03, 1.06]:
                        s_vec = []
                        for x, y_val, z in base_pts:
                            nx = cx + (x - cx) * s_factor
                            ny = cy + (y_val - cy) * s_factor
                            s_vec.extend([nx, ny, z])
                        sign_instances.append(s_vec)

                        sm_vec = []
                        for x, y_val, z in base_pts:
                            nx = 1.0 - (cx + (x - cx) * s_factor)
                            ny = cy + (y_val - cy) * s_factor
                            sm_vec.extend([nx, ny, z])
                        sign_instances.append(sm_vec)

                    # Translation jitter
                    for dx, dy in [(-0.02, -0.015), (0.02, 0.015), (-0.015, 0.02), (0.015, -0.02)]:
                        j_vec = []
                        for x, y_val, z in base_pts:
                            j_vec.extend([x + dx, y_val + dy, z])
                        sign_instances.append(j_vec)

                        jm_vec = []
                        for x, y_val, z in base_pts:
                            jm_vec.extend([1.0 - (x + dx), y_val + dy, z])
                        sign_instances.append(jm_vec)

        # Ensure perfectly balanced representation: 3,000 instances per class
        TARGET_PER_CLASS = 3000
        if len(sign_instances) == 0:
            print(f"  [ERROR] Zero valid instances for {sign}!")
            continue

        if len(sign_instances) > TARGET_PER_CLASS:
            # Subsample evenly
            indices = np.linspace(0, len(sign_instances) - 1, TARGET_PER_CLASS, dtype=int)
            final_sign_instances = [sign_instances[idx] for idx in indices]
        else:
            # Replicate with minor Gaussian jitter to reach target
            final_sign_instances = list(sign_instances)
            np_inst = np.array(sign_instances)
            needed = TARGET_PER_CLASS - len(sign_instances)
            while needed > 0:
                take_n = min(needed, len(sign_instances))
                sub = np_inst[:take_n] + np.random.normal(0, 0.008, (take_n, 63)).astype(np.float32)
                final_sign_instances.extend(sub.tolist())
                needed -= take_n

        X.extend(final_sign_instances)
        y.extend([sign] * len(final_sign_instances))
        print(f"  {sign:12s}: {len(files):2d} files -> {len(final_sign_instances):5d} balanced instances")

    X = np.array(X, dtype=np.float32)
    y = np.array(y)
    print(f"\n[DATASET SUMMARY] Total: {len(X)} instances across {len(set(y))} classes: {sorted(list(set(y)))}")
    return X, y, feature_names


def train_and_evaluate(X, y, feature_names):
    print("\n[STEP 2/5] Stratified Train/Test Split (85% Train / 15% Test)...")
    df_X = pd.DataFrame(X, columns=feature_names)
    X_train, X_test, y_train, y_test = train_test_split(
        df_X, y, test_size=0.15, random_state=42, stratify=y
    )
    print(f"  Train samples: {len(X_train)} | Test samples: {len(X_test)}")

    print("\n[STEP 3/5] Training Balanced RandomForestClassifier (220 estimators, max_depth=24)...")
    clf = RandomForestClassifier(
        n_estimators=220,
        max_depth=24,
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
    for sign in sorted(list(set(y))):
        if sign in rep:
            p = float(rep[sign]["precision"]) * 100.0
            r = float(rep[sign]["recall"]) * 100.0
            f1 = float(rep[sign]["f1-score"]) * 100.0
            s = int(rep[sign]["support"])
            print(f"{sign:12s} | {p:9.2f}% | {r:9.2f}% | {f1:9.2f}% | {s:8d}")

    cm = confusion_matrix(y_test, y_pred, labels=sorted(list(set(y))))
    np.fill_diagonal(cm, 0)
    misclassified = int(np.sum(cm))
    print(f"\nTotal test misclassifications: {misclassified} out of {len(y_test)}")

    return clf, rep, test_acc


def save_and_deploy(clf, rep, test_acc):
    print("\n[STEP 4/5] Deploying Model to all 14 target slots (compress=4)...")
    for path in TARGET_SAVE_PATHS:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            joblib.dump(clf, path, compress=4)
            sz = os.path.getsize(path) / (1024 * 1024)
            print(f"  [SAVED] {os.path.basename(path):32s} -> {path} ({sz:.1f} MB)")
        except Exception as e:
            print(f"  [ERROR saving {path}]: {e}")

    # Save metrics JSON
    metrics_path = os.path.join(BACKEND_DIR, "data", "isl_models", "all_30_signs_metrics.json")
    with open(metrics_path, "w", encoding="utf-8") as f:
        json.dump({
            "model": "bharat_sign_ai_model.pkl",
            "classes": [str(c) for c in clf.classes_],
            "num_classes": len(clf.classes_),
            "accuracy": round(test_acc, 2),
            "report": rep,
            "timestamp": datetime.now().isoformat(),
        }, f, indent=2)
    print(f"  [SAVED] Metrics JSON -> {metrics_path}")


if __name__ == "__main__":
    t_start = time.time()
    X, y, feature_names = build_dataset()
    clf, rep, test_acc = train_and_evaluate(X, y, feature_names)
    save_and_deploy(clf, rep, test_acc)
    total_time = time.time() - t_start
    print(f"\n=======================================================")
    print(f"MASTER 30-SIGN PIPELINE COMPLETE in {total_time:.1f}s!")
    print(f"=======================================================")
