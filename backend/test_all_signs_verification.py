import sys
import os
import json
import glob

sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
sys.stdout.reconfigure(encoding='utf-8')
from app.ai.colab_model_service import colab_model_service

print("Model loaded:", colab_model_service.is_available())
print("Classes count:", len(colab_model_service.classes_))

# Test across multiple signs from dataset
test_signs = [
    'HELLO', 'NARROW', 'FAST', 'SLOW', 'LARGE', 'SMALL', 'HAPPY', 'SAD',
    'CLEAN', 'DIRTY', 'STRONG', 'WEAK', 'EAT', 'DRINK', 'WATER',
    'YES', 'NO', 'THANK_YOU', 'SORRY'
]

print("\n--- INDIVIDUAL SIGN RECOGNITION TEST ---")
for s in test_signs:
    pattern = os.path.join(os.path.dirname(__file__), "data", "isl_recordings", s, "*.json")
    files = glob.glob(pattern)
    if not files:
        print(f"{s:12s} -> No files found!")
        continue
    with open(files[0], "r", encoding="utf-8") as f:
        rec = json.load(f)
    frames = rec.get("frames", [])
    if not frames:
        continue
    # Find the best active frame in this recording
    best_res = None
    best_conf = -1.0
    for fr in frames:
        hands = fr.get("hands", [])
        if not hands or len(hands[0]) < 21:
            continue
        h = hands[0]
        if h[0].get("y", 0.0) > 0.88:
            continue
        r = colab_model_service.predict_from_landmarks(h)
        if r.get("confidence", 0.0) > best_conf:
            best_conf = r.get("confidence", 0.0)
            best_res = r
            if r.get("sign") == s:
                break

    if best_res:
        sign = best_res.get("sign")
        conf = best_res.get("confidence", 0.0)
        disp = best_res.get("display")
        match = "PASS" if sign == s else "FAIL"
        print(f"[{match}] {s:12s} -> Predicted: {str(sign):12s} | Conf: {conf:.2f} | Display: {disp}")
    else:
        print(f"[FAIL] {s:12s} -> No active frame found")

print("\n--- LOUD ANATOMICAL SUPPRESSION TEST ---")
loud_pattern = os.path.join(os.path.dirname(__file__), "data", "isl_recordings", "LOUD", "*.json")
loud_files = glob.glob(loud_pattern)
if loud_files:
    with open(loud_files[0], "r", encoding="utf-8") as f:
        l_rec = json.load(f)
    for fr in l_rec.get("frames", []):
        h = fr["hands"][0]
        if h[0]["y"] <= 0.40:
            res_ear = colab_model_service.predict_from_landmarks(h)
            print(f"LOUD at ear height  (wrist_y={h[0]['y']:.2f}): Pred={res_ear.get('sign')}, Conf={res_ear.get('confidence'):.2f}, Detected={res_ear.get('detected')}")
            
            # Shifted down to torso/chest (wrist_y = 0.65)
            h_torso = [{"x": pt["x"], "y": pt["y"] + 0.35, "z": pt["z"]} for pt in h]
            res_torso = colab_model_service.predict_from_landmarks(h_torso)
            print(f"LOUD at torso level (wrist_y={h_torso[0]['y']:.2f}): Pred={res_torso.get('sign')}, Detected={res_torso.get('detected')}, Status={res_torso.get('status')}")
            break
