"""Train temporal classifiers on uploaded landmark sequences and register candidate checkpoints."""

import os
import json
import time
import uuid
import datetime
import threading
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.data import Dataset, DataLoader

from app.database import get_db, MODELS_DIR, LANDMARKS_DIR
from app.ai.include.models import INCLUDELSTM, INCLUDEFastCNN
class KeypointSequenceDataset(Dataset):
    def __init__(self, X: np.ndarray, y: np.ndarray):
        self.X = torch.tensor(X, dtype=torch.float32)
        self.y = torch.tensor(y, dtype=torch.long)

    def __len__(self):
        return len(self.X)

    def __getitem__(self, idx):
        return self.X[idx], self.y[idx]


class AsynchronousTrainingEngine:
    """Dispatch and track video training jobs."""

    def __init__(self):
        self.active_jobs: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def start_training_job(
        self,
        job_id: str,
        name: str = "ISL Incremental Training",
        epochs: int = 12,
        batch_size: int = 16,
        learning_rate: float = 0.001,
        architecture: str = "lstm",
    ) -> Dict[str, Any]:
        """Launches a real asynchronous background training job."""
        conn = get_db()
        cursor = conn.cursor()
        now = datetime.datetime.utcnow().isoformat()

        cursor.execute(
            """
            INSERT INTO training_jobs (id, name, status, progress, current_step, created_at, log_output)
            VALUES (?, ?, 'preparing_dataset', 5.0, 'Scanning verified video dataset', ?, 'Job initialized.')
            """,
            (job_id, name, now),
        )
        conn.commit()
        conn.close()

        # Start thread
        thread = threading.Thread(
            target=self._run_training_worker,
            args=(job_id, name, epochs, batch_size, learning_rate, architecture),
            daemon=True,
        )
        thread.start()

        return {
            "success": True,
            "job_id": job_id,
            "status": "preparing_dataset",
            "message": "Asynchronous training job dispatched successfully.",
        }

    def _update_job(
        self,
        job_id: str,
        status: Optional[str] = None,
        progress: Optional[float] = None,
        current_step: Optional[str] = None,
        log_line: Optional[str] = None,
        error_message: Optional[str] = None,
        metrics: Optional[Dict[str, Any]] = None,
        dataset_split: Optional[Dict[str, Any]] = None,
        model_version_id: Optional[str] = None,
        completed: bool = False,
    ):
        conn = get_db()
        cursor = conn.cursor()

        updates = []
        params = []

        if status:
            updates.append("status = ?")
            params.append(status)
        if progress is not None:
            updates.append("progress = ?")
            params.append(round(progress, 1))
        if current_step:
            updates.append("current_step = ?")
            params.append(current_step)
        if error_message:
            updates.append("error_message = ?")
            params.append(error_message)
        if metrics:
            updates.append("metrics = ?")
            params.append(json.dumps(metrics))
        if dataset_split:
            updates.append("dataset_split = ?")
            params.append(json.dumps(dataset_split))
        if model_version_id:
            updates.append("model_version_id = ?")
            params.append(model_version_id)
        if completed:
            updates.append("completed_at = ?")
            params.append(datetime.datetime.utcnow().isoformat())

        if log_line:
            timestamp = datetime.datetime.utcnow().strftime("%H:%M:%S")
            formatted_line = f"[{timestamp}] {log_line}\n"
            updates.append("log_output = COALESCE(log_output, '') || ?")
            params.append(formatted_line)

        if updates:
            params.append(job_id)
            query = f"UPDATE training_jobs SET {', '.join(updates)} WHERE id = ?"
            cursor.execute(query, tuple(params))
            conn.commit()

        conn.close()

    def _run_training_worker(
        self,
        job_id: str,
        name: str,
        epochs: int,
        batch_size: int,
        learning_rate: float,
        architecture: str,
    ):
        """Worker thread executing the real neural model training."""
        try:
            self._update_job(
                job_id,
                status="preparing_dataset",
                progress=10.0,
                current_step="Loading labeled video sequences and base features",
                log_line="Collecting extracted landmarks from database...",
            )

            conn = get_db()
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id, label, landmarks_filepath FROM videos WHERE status = 'processed' AND landmarks_filepath IS NOT NULL AND label IS NOT NULL"
            )
            rows = cursor.fetchall()
            conn.close()

            samples = {}
            for row in rows:
                label = row["label"].strip().lower()
                try:
                    sequence = np.load(row["landmarks_filepath"], allow_pickle=False)
                except (OSError, ValueError) as exc:
                    self._update_job(job_id, log_line=f"Skipped unreadable landmarks: {exc}")
                    continue
                if label and sequence.shape == (16, 134) and np.isfinite(sequence).all():
                    sequence = np.asarray(sequence, dtype=np.float32)
                    samples.setdefault(label, {})[sequence.tobytes()] = sequence

            if len(samples) < 2 or any(len(group) < 2 for group in samples.values()):
                raise ValueError("Training needs at least two labels and two distinct processed videos per label.")
            label_to_id = {label: i for i, label in enumerate(sorted(samples))}
            id_to_label = {i: label for label, i in label_to_id.items()}
            num_classes = len(label_to_id)
            rng = np.random.default_rng(42)
            X_train, y_train, X_val, y_val = [], [], [], []
            for label, group in samples.items():
                clips = list(group.values())
                order = rng.permutation(len(clips))
                holdout = max(1, round(0.2 * len(clips)))
                for index in order[:holdout]:
                    X_val.append(clips[index])
                    y_val.append(label_to_id[label])
                for index in order[holdout:]:
                    clip = clips[index]
                    X_train.append(clip)
                    y_train.append(label_to_id[label])
                    for _ in range(5):
                        jitter = rng.normal(0, 0.015, size=clip.shape).astype(np.float32)
                        X_train.append(clip * rng.uniform(0.95, 1.05) + jitter)
                        y_train.append(label_to_id[label])
            X_train, X_val = np.stack(X_train), np.stack(X_val)
            y_train, y_val = np.array(y_train), np.array(y_val)
            split_summary = {
                "total_samples": len(X_train) + len(X_val), "train_samples": len(X_train),
                "val_samples": len(X_val), "classes_count": num_classes,
                "user_videos_used": sum(map(len, samples.values())),
            }

            self._update_job(
                job_id,
                status="training",
                progress=20.0,
                current_step="Starting PyTorch neural training loop",
                dataset_split=split_summary,
                log_line=f"Dataset prepared: {len(X_train)} train samples, {len(X_val)} validation samples.",
            )

            # 4. Neural Network Architecture Setup
            device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
            if architecture == "cnn":
                model = INCLUDEFastCNN(n_classes=num_classes).to(device)
            else:
                model = INCLUDELSTM(n_classes=num_classes).to(device)

            train_dataset = KeypointSequenceDataset(X_train, y_train)
            val_dataset = KeypointSequenceDataset(X_val, y_val)

            train_loader = DataLoader(train_dataset, batch_size=batch_size, shuffle=True)
            val_loader = DataLoader(val_dataset, batch_size=batch_size, shuffle=False)

            criterion = nn.CrossEntropyLoss()
            optimizer = torch.optim.AdamW(model.parameters(), lr=learning_rate, weight_decay=1e-4)

            epoch_history = []
            val_acc = 0.0

            # 5. Training Loop
            for epoch in range(1, epochs + 1):
                model.train()
                total_loss = 0.0
                correct = 0
                total = 0

                for batch_x, batch_y in train_loader:
                    batch_x, batch_y = batch_x.to(device), batch_y.to(device)
                    optimizer.zero_grad()
                    out = model(batch_x)
                    loss = criterion(out, batch_y)
                    loss.backward()
                    optimizer.step()

                    total_loss += loss.item() * len(batch_y)
                    preds = torch.argmax(out, dim=1)
                    correct += (preds == batch_y).sum().item()
                    total += len(batch_y)

                train_acc = round((correct / total) * 100, 2)
                avg_loss = round(total_loss / total, 4)

                # Validation step
                model.eval()
                val_correct = 0
                val_total = 0
                with torch.no_grad():
                    for batch_x, batch_y in val_loader:
                        batch_x, batch_y = batch_x.to(device), batch_y.to(device)
                        out = model(batch_x)
                        preds = torch.argmax(out, dim=1)
                        val_correct += (preds == batch_y).sum().item()
                        val_total += len(batch_y)

                val_acc = round((val_correct / val_total) * 100, 2) if val_total > 0 else 0.0

                epoch_history.append(
                    {
                        "epoch": epoch,
                        "loss": avg_loss,
                        "train_acc": train_acc,
                        "val_acc": val_acc,
                    }
                )

                prog = 20.0 + (epoch / epochs) * 65.0
                self._update_job(
                    job_id,
                    progress=prog,
                    current_step=f"Training Epoch {epoch}/{epochs}",
                    log_line=f"Epoch {epoch}/{epochs} | Loss: {avg_loss} | Train Acc: {train_acc}% | Val Acc: {val_acc}%",
                )
                time.sleep(0.1)

            # 6. Model Evaluation & Confusion Matrix
            self._update_job(
                job_id,
                status="evaluating",
                progress=88.0,
                current_step="Computing validation metrics and confusion matrix",
                log_line="Running final multi-class evaluation...",
            )

            # Compute confusion matrix on validation set
            confusion = np.zeros((num_classes, num_classes), dtype=int)
            model.eval()
            with torch.no_grad():
                for batch_x, batch_y in val_loader:
                    batch_x, batch_y = batch_x.to(device), batch_y.to(device)
                    out = model(batch_x)
                    preds = torch.argmax(out, dim=1).cpu().numpy()
                    targets = batch_y.cpu().numpy()
                    for t, p in zip(targets, preds):
                        confusion[t, p] += 1

            # 7. Checkpointing & Model Registration
            model_ver_id = f"isl-model-{job_id}"
            model_filename = f"{model_ver_id}.pth"
            model_path = MODELS_DIR / model_filename
            torch.save(model.state_dict(), str(model_path))

            # Also save metadata
            meta_filename = f"{model_ver_id}_meta.json"
            meta_path = MODELS_DIR / meta_filename
            meta_data = {
                "version_id": model_ver_id,
                "architecture": architecture,
                "num_classes": num_classes,
                "label_to_id": label_to_id,
                "id_to_label": id_to_label,
                "validation_accuracy": val_acc,
                "training_history": epoch_history,
                "created_at": datetime.datetime.utcnow().isoformat(),
            }
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(meta_data, f, indent=2)

            # Register in DB
            conn = get_db()
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO registered_models (
                    id, version, architecture, weights_path, metadata_path,
                    num_classes, classes_json, validation_accuracy, test_accuracy,
                    confusion_matrix_json, is_active, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    model_ver_id,
                    model_ver_id,
                    architecture,
                    str(model_path),
                    str(meta_path),
                    num_classes,
                    json.dumps(id_to_label),
                    val_acc,
                    None,
                    json.dumps(confusion.tolist()),
                    datetime.datetime.utcnow().isoformat(),
                ),
            )
            conn.commit()
            conn.close()

            # 9. Mark Job as Completed
            metrics_summary = {
                "final_validation_acc": val_acc,
                "epochs_trained": epochs,
                "history": epoch_history,
            }
            self._update_job(
                job_id,
                status="completed",
                progress=100.0,
                current_step="Training completed and validated",
                metrics=metrics_summary,
                model_version_id=model_ver_id,
                log_line=f"Success! Model {model_ver_id} saved for review with {val_acc}% validation accuracy.",
                completed=True,
            )

        except Exception as err:
            import traceback
            tb = traceback.format_exc()
            self._update_job(
                job_id,
                status="failed",
                current_step="Failed during training execution",
                error_message=str(err),
                log_line=f"FATAL ERROR:\n{tb}",
                completed=True,
            )


# Singleton instance
training_engine = AsynchronousTrainingEngine()
