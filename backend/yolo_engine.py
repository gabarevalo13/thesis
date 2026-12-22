"""Unified local inference engine supporting RF-DETR Semantic/Instance Segmentation and Ultralytics YOLO."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

# Map raw model labels to clean GCS display labels
CLASS_LABEL_MAP: dict[str, str] = {
    "damaged_structure": "Damaged House",
    "damaged_house": "Damaged House",
    "debris_hazard": "Debris Hazard",
    "flooded_area": "Flood",
    "flood": "Flood",
    "human_survivor": "Human Survivor",
    "landslide_erosion": "Landslide",
    "landslide": "Landslide",
    "passable_road": "Passable Road",
}

# Default alphabetical Roboflow class order (used when checkpoint args['class_names'] is None).
# For 7-channel semantic checkpoints, index 0 is automatically prepended as "background".
# Override in .env with DISLOCATE_CLASS_NAMES=background,class1,class2,... if your order differs.
DEFAULT_RFDETR_CLASSES: list[str] = [
    "damaged_structure",
    "debris_hazard",
    "flooded_area",
    "human_survivor",
    "landslide_erosion",
    "passable_road",
]

# Classes ignored during inference/drawing
IGNORED_CLASSES = {"background", "bg", "none"}

# BGR colors matching the DISLOCATE tactical palette
CLASS_COLORS_BGR: dict[str, tuple[int, int, int]] = {
    "Flood": (233, 165, 14),          # #0EA5E9 (sky blue)
    "Landslide": (11, 158, 245),      # #F59E0B (amber)
    "Damaged House": (68, 68, 239),   # #EF4444 (red)
    "Human Survivor": (153, 72, 236), # #EC4899 (magenta)
    "Debris Hazard": (247, 85, 168),  # #A855F7 (purple)
    "Passable Road": (129, 185, 16),  # #10B981 (emerald)
}
DEFAULT_COLOR_BGR = (248, 189, 56)


def _parse_env_class_names() -> list[str] | None:
    raw = os.getenv("DISLOCATE_CLASS_NAMES", "").strip()
    if not raw:
        return None
    names = [part.strip() for part in raw.split(",") if part.strip()]
    return names or None


class YoloEngine:
    """Loads RF-DETR Semantic Segmentation, RF-DETR Instance Segmentation, or Ultralytics YOLO."""

    def __init__(
        self,
        model_path: Path | str,
        conf_threshold: float = 0.35,
        mask_alpha: float = 0.38,
        min_region_area_ratio: float = 0.0015,
    ) -> None:
        self.model_path = Path(model_path)
        self.conf_threshold = float(conf_threshold)
        self.mask_alpha = float(mask_alpha)
        self.min_region_area_ratio = float(min_region_area_ratio)

        self.backend = "none"  # "rfdetr_semantic" | "rfdetr" | "yolo" | "none"
        self.model = None
        self.model_loaded = False
        self.model_task = "unknown"
        self.model_display_name = "AI"
        self.model_error: str | None = None
        self.cuda_available = False
        self.device_label = "CPU"

        # RF-DETR state
        self._rfdetr_names: dict[int, str] = {}
        self._rfdetr_resolution: int = 384
        self._rfdetr_backbone: Any = None
        self._rfdetr_seg_head: Any = None
        self._rfdetr_semantic_embed: Any = None

        self._load_model()

    @staticmethod
    def _inspect_checkpoint(model_path: Path) -> dict[str, Any]:
        """Inspect a .pt file to detect RF-DETR Semantic, RF-DETR Instance, or YOLO."""
        import torch

        ckpt = torch.load(str(model_path), map_location="cpu", weights_only=False)
        info: dict[str, Any] = {
            "is_rfdetr": False,
            "is_rfdetr_semantic": False,
            "resolution": None,
            "num_classes": None,
            "num_blocks": 1,
            "ckpt_names": None,
            "state_dict": None,
        }
        if not isinstance(ckpt, dict):
            return info

        model_obj = ckpt.get("model")
        args = ckpt.get("args")
        is_state_dict = isinstance(model_obj, dict)

        has_dinov2 = is_state_dict and any(
            "backbone.0.encoder.encoder.embeddings" in k for k in model_obj.keys()
        )
        has_rfdetr_args = isinstance(args, dict) and (
            "group_detr" in args or "mask_point_sample_ratio" in args
        )
        if not (has_dinov2 or has_rfdetr_args):
            return info

        info["is_rfdetr"] = True
        info["state_dict"] = model_obj if is_state_dict else None

        if is_state_dict:
            if "semantic_embed.weight" in model_obj:
                info["is_rfdetr_semantic"] = True
                info["num_classes"] = int(model_obj["semantic_embed.weight"].shape[0])

            block_indices = set()
            for k in model_obj.keys():
                if k.startswith("segmentation_head.blocks."):
                    parts = k.split(".")
                    if len(parts) > 2 and parts[2].isdigit():
                        block_indices.add(int(parts[2]))
            if block_indices:
                info["num_blocks"] = max(block_indices) + 1

            patch_w = model_obj.get(
                "backbone.0.encoder.encoder.embeddings.patch_embeddings.projection.weight"
            )
            pos_emb = model_obj.get(
                "backbone.0.encoder.encoder.embeddings.position_embeddings"
            )
            if patch_w is not None and pos_emb is not None and len(patch_w.shape) == 4:
                patch_size = int(patch_w.shape[-1])
                grid = int(round((int(pos_emb.shape[1]) - 1) ** 0.5))
                if grid > 0 and patch_size > 0:
                    info["resolution"] = grid * patch_size

        if isinstance(args, dict) and isinstance(args.get("class_names"), (list, tuple)):
            info["ckpt_names"] = [str(c) for c in args["class_names"]]

        return info

    def _resolve_rfdetr_names(
        self, num_classes: int | None, ckpt_names: list[str] | None, is_semantic: bool
    ) -> dict[int, str]:
        env_names = _parse_env_class_names()
        if env_names:
            if is_semantic and num_classes == len(env_names) + 1 and env_names[0].lower() not in IGNORED_CLASSES:
                env_names = ["background"] + env_names
            return {i: name for i, name in enumerate(env_names)}

        if ckpt_names:
            names = list(ckpt_names)
            if is_semantic and num_classes == len(names) + 1 and names[0].lower() not in IGNORED_CLASSES:
                names = ["background"] + names
            return {i: name for i, name in enumerate(names)}

        base = list(DEFAULT_RFDETR_CLASSES)
        if is_semantic and (num_classes is None or num_classes == len(base) + 1):
            base = ["background"] + base
        return {i: name for i, name in enumerate(base)}

    def _load_rfdetr_semantic(self, info: dict[str, Any]) -> None:
        import torch
        import torch.nn as nn
        import rfdetr

        res = int(info["resolution"] or 384)
        num_classes = int(info["num_classes"] or 7)
        num_blocks = int(info["num_blocks"] or 1)
        state_dict: dict[str, Any] = info["state_dict"]
        device = torch.device("cuda" if self.cuda_available else "cpu")

        res_to_cls_name = {
            312: "RFDETRSegNano",
            384: "RFDETRSegSmall",
            432: "RFDETRSegMedium",
            504: "RFDETRSegLarge",
            624: "RFDETRSegXLarge",
            768: "RFDETRSeg2XLarge",
        }
        cls_name = res_to_cls_name.get(res, "RFDETRSegSmall")
        cls = getattr(rfdetr, cls_name, rfdetr.RFDETRSegSmall)

        wrapper = cls(pretrain_weights=None, device=str(device), resolution=res)
        lwdetr = getattr(wrapper.model, "model", wrapper.model)

        backbone = lwdetr.backbone
        seg_head = lwdetr.segmentation_head
        if hasattr(seg_head, "blocks") and len(seg_head.blocks) > num_blocks:
            seg_head.blocks = nn.ModuleList(list(seg_head.blocks)[:num_blocks])

        in_ch = int(state_dict["semantic_embed.weight"].shape[1])
        semantic_embed = nn.Conv2d(in_ch, num_classes, kernel_size=1)

        bb_sd = {k[len("backbone."):]: v for k, v in state_dict.items() if k.startswith("backbone.")}
        sh_sd = {k[len("segmentation_head."):]: v for k, v in state_dict.items() if k.startswith("segmentation_head.")}
        se_sd = {k[len("semantic_embed."):]: v for k, v in state_dict.items() if k.startswith("semantic_embed.")}

        bb_res = backbone.load_state_dict(bb_sd, strict=False)
        sh_res = seg_head.load_state_dict(sh_sd, strict=False)
        semantic_embed.load_state_dict(se_sd, strict=True)

        backbone.to(device).eval()
        seg_head.to(device).eval()
        semantic_embed.to(device).eval()

        self._rfdetr_resolution = res
        self._rfdetr_backbone = backbone
        self._rfdetr_seg_head = seg_head
        self._rfdetr_semantic_embed = semantic_embed
        self._rfdetr_names = self._resolve_rfdetr_names(num_classes, info["ckpt_names"], is_semantic=True)

        self.model = wrapper
        self.backend = "rfdetr_semantic"
        self.model_task = "semantic"
        self.model_display_name = "RF-DETR-Sem"
        self.model_loaded = True
        self.model_error = None

        print(
            f"[AI ENGINE] Loaded RF-DETR Semantic ({cls_name} backbone, {self.device_label}) "
            f"res={res} classes={self._rfdetr_names} "
            f"missing_bb={len(bb_res.missing_keys)} missing_sh={len(sh_res.missing_keys)} "
            f"unexpected_bb={len(bb_res.unexpected_keys)} unexpected_sh={len(sh_res.unexpected_keys)}",
            flush=True,
        )

    def _load_rfdetr_instance(self, info: dict[str, Any]) -> None:
        import rfdetr

        res = info["resolution"]
        res_to_cls_name = {
            312: "RFDETRSegNano",
            384: "RFDETRSegSmall",
            432: "RFDETRSegMedium",
            504: "RFDETRSegLarge",
            624: "RFDETRSegXLarge",
            768: "RFDETRSeg2XLarge",
        }
        candidates = [res_to_cls_name[res]] if res in res_to_cls_name else []
        for fallback in ("RFDETRSegSmall", "RFDETRSegNano", "RFDETRSegMedium", "RFDETRSegLarge"):
            if fallback not in candidates:
                candidates.append(fallback)

        device = "cuda" if self.cuda_available else "cpu"
        last_err: Exception | None = None
        for cls_name in candidates:
            cls = getattr(rfdetr, cls_name, None)
            if cls is None:
                continue
            try:
                kwargs: dict[str, Any] = {"pretrain_weights": str(self.model_path), "device": device}
                if res is not None:
                    kwargs["resolution"] = res
                self.model = cls(**kwargs)
                self.backend = "rfdetr"
                self.model_task = "segment"
                self.model_display_name = cls_name
                self.model_loaded = True
                self.model_error = None
                break
            except Exception as exc:
                last_err = exc
                self.model = None

        if not self.model_loaded:
            raise RuntimeError(f"Failed to load RF-DETR checkpoint: {last_err}")

        self._rfdetr_names = self._resolve_rfdetr_names(None, info["ckpt_names"], is_semantic=False)
        print(
            f"[AI ENGINE] Loaded {self.model_display_name} ({self.device_label}) "
            f"res={res} classes={self._rfdetr_names}",
            flush=True,
        )

    def _load_model(self) -> None:
        if not self.model_path.exists():
            self.model_error = "Configured AI model not found."
            return

        try:
            import torch

            self.cuda_available = bool(torch.cuda.is_available())
            self.device_label = "CUDA" if self.cuda_available else "CPU"

            info = self._inspect_checkpoint(self.model_path)
            if info["is_rfdetr_semantic"]:
                self._load_rfdetr_semantic(info)
                return
            if info["is_rfdetr"]:
                self._load_rfdetr_instance(info)
                return

            from ultralytics import YOLO

            self.model = YOLO(str(self.model_path))
            self.backend = "yolo"
            self.model_task = str(getattr(self.model, "task", "detect"))
            self.model_display_name = "YOLO"
            self.model_loaded = True
            self.model_error = None
        except Exception as exc:
            self.model = None
            self.backend = "none"
            self.model_loaded = False
            self.model_error = str(exc)
            print(f"[AI ENGINE ERROR] {exc}", flush=True)

    def get_status(self) -> dict[str, Any]:
        """Return model metadata merged into /api/status and /api/system/info (filename hidden)."""
        task_label = {
            "semantic": "Semantic Segmentation",
            "segment": "Instance Segmentation",
            "detect": "Object Detection",
        }.get(self.model_task, self.model_task.title())

        return {
            "model_name": self.model_display_name or "AI",
            "model_loaded": self.model_loaded,
            "model_task": self.model_task,
            "model_mode": (
                f"{self.model_display_name} ({task_label})"
                if self.model_loaded
                else "Pass-Through (No Model Loaded)"
            ),
            "model_error": self.model_error,
            "conf_threshold": self.conf_threshold,
            "cuda_available": self.cuda_available,
            "device_label": self.device_label,
        }

    @staticmethod
    def _normalize_label(raw_name: str) -> str:
        key = raw_name.strip().lower().replace(" ", "_").replace("-", "_")
        if key in CLASS_LABEL_MAP:
            return CLASS_LABEL_MAP[key]
        return raw_name.replace("_", " ").strip().title()

    @staticmethod
    def _simplify_polygon(poly_xy: np.ndarray, frame_w: int, frame_h: int) -> list[list[int]]:
        """Convert a polygon array to a compact, JSON-serializable int point list."""
        if poly_xy is None or len(poly_xy) < 3:
            return []
        pts = np.round(poly_xy).astype(np.int32).reshape(-1, 2)
        pts[:, 0] = np.clip(pts[:, 0], 0, max(0, frame_w - 1))
        pts[:, 1] = np.clip(pts[:, 1], 0, max(0, frame_h - 1))

        peri = cv2.arcLength(pts.reshape(-1, 1, 2), True)
        if peri > 0:
            approx = cv2.approxPolyDP(pts.reshape(-1, 1, 2), 0.004 * peri, True)
            pts = approx.reshape(-1, 2)

        return pts.tolist() if len(pts) >= 3 else []

    def _infer_rfdetr_semantic(self, frame: np.ndarray) -> list[dict[str, Any]]:
        """Run local RF-DETR semantic segmentation and extract per-region masks, real confidence, & boxes."""
        import torch
        import torch.nn.functional as F
        try:
            from rfdetr.utilities.tensors import NestedTensor
        except ImportError:
            from rfdetr.util.misc import NestedTensor

        h, w = frame.shape[:2]
        res = self._rfdetr_resolution
        device = next(self._rfdetr_semantic_embed.parameters()).device

        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        resized = cv2.resize(rgb, (res, res), interpolation=cv2.INTER_LINEAR)
        arr = resized.astype(np.float32) / 255.0
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        arr = (arr - mean) / std
        inp = torch.from_numpy(arr).permute(2, 0, 1).unsqueeze(0).to(device)
        mask = torch.zeros((1, res, res), dtype=torch.bool, device=device)

        try:
            with torch.inference_mode():
                backbone_out = self._rfdetr_backbone(NestedTensor(inp, mask))
                feats = backbone_out[0] if isinstance(backbone_out, tuple) else backbone_out
                first_feat = feats[0] if isinstance(feats, (list, tuple)) else feats
                spatial = first_feat.tensors if hasattr(first_feat, "tensors") else first_feat
                ds = int(getattr(self._rfdetr_seg_head, "downsample_ratio", 4) or 4)
                target_hw = (max(1, res // ds), max(1, res // ds))
                if spatial.shape[-2:] != target_hw:
                    spatial = F.interpolate(
                        spatial, size=target_hw, mode="bilinear", align_corners=False
                    )
                for blk in self._rfdetr_seg_head.blocks:
                    spatial = blk(spatial)
                spatial = self._rfdetr_seg_head.spatial_features_proj(spatial)
                logits = self._rfdetr_semantic_embed(spatial)
                logits = F.interpolate(logits, size=(h, w), mode="bilinear", align_corners=False)
                probs = torch.softmax(logits, dim=1)
                conf_map, pred_map = probs.max(dim=1)
                pred_np = pred_map[0].cpu().numpy().astype(np.int32)
                conf_np = conf_map[0].cpu().numpy().astype(np.float32)
                pred_np[conf_np < self.conf_threshold] = 0
        except Exception as exc:
            print(f"[RFDETR SEMANTIC INFER ERROR] {exc}", flush=True)
            return []

        return self._extract_semantic_detections(
            pred_np, self._rfdetr_names, w, h, conf_map=conf_np
        )

    def _infer_rfdetr_instance(self, frame: np.ndarray) -> list[dict[str, Any]]:
        """Run local RF-DETR instance segmentation and normalize to DISLOCATE detections."""
        h, w = frame.shape[:2]
        frame_area = float(max(1, w * h))
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        pil_img = Image.fromarray(rgb)

        try:
            res = self.model.predict(pil_img, threshold=self.conf_threshold)
        except Exception as exc:
            print(f"[RFDETR INFER ERROR] {exc}", flush=True)
            return []

        if res is None:
            return []

        xyxy = getattr(res, "xyxy", None)
        if xyxy is None or len(xyxy) == 0:
            return []

        confs = getattr(res, "confidence", None)
        class_ids = getattr(res, "class_id", None)
        masks = getattr(res, "mask", None)

        detections: list[dict[str, Any]] = []
        for idx in range(len(xyxy)):
            cls_int = int(class_ids[idx]) if class_ids is not None else 0
            raw_name = self._rfdetr_names.get(cls_int)
            if raw_name is None and (cls_int - 1) in self._rfdetr_names:
                raw_name = self._rfdetr_names[cls_int - 1]
            if raw_name is None:
                raw_name = str(cls_int)

            if raw_name.strip().lower() in IGNORED_CLASSES:
                continue

            conf = round(float(confs[idx]), 3) if confs is not None else 1.0
            x1, y1, x2, y2 = [int(round(v)) for v in xyxy[idx].tolist()]
            x1, y1 = max(0, min(w - 1, x1)), max(0, min(h - 1, y1))
            x2, y2 = max(0, min(w - 1, x2)), max(0, min(h - 1, y2))

            poly: list[list[int]] = []
            coverage_pct: float | None = None

            if masks is not None and idx < len(masks):
                m = np.asarray(masks[idx])
                if m.ndim == 3:
                    m = np.squeeze(m)
                if m.ndim == 2:
                    if m.shape[0] != h or m.shape[1] != w:
                        m = cv2.resize(
                            m.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST
                        )
                    binary = (m > 0).astype(np.uint8) * 255
                    pixel_count = int(np.count_nonzero(binary))
                    coverage_pct = round((pixel_count / frame_area) * 100.0, 1)
                    contours, _ = cv2.findContours(
                        binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
                    )
                    if contours:
                        largest = max(contours, key=cv2.contourArea)
                        poly = self._simplify_polygon(largest.reshape(-1, 2), w, h)

            detections.append(
                {
                    "class": self._normalize_label(raw_name),
                    "raw_class": raw_name,
                    "confidence": conf,
                    "coverage_pct": coverage_pct,
                    "is_semantic": False,
                    "bbox": [x1, y1, x2, y2],
                    "bbox_norm": [
                        round(x1 / w, 4),
                        round(y1 / h, 4),
                        round(x2 / w, 4),
                        round(y2 / h, 4),
                    ],
                    "mask_polygon": poly,
                }
            )

        detections.sort(key=lambda d: float(d.get("confidence") or 0.0), reverse=True)
        return detections

    def _extract_semantic_detections(
        self,
        sem_mask_obj: Any,
        names: dict[int, str],
        w: int,
        h: int,
        conf_map: np.ndarray | None = None,
    ) -> list[dict[str, Any]]:
        """Convert a (H, W) semantic class map into per-region polygons, real confidence, and boxes."""
        raw_data = getattr(sem_mask_obj, "data", sem_mask_obj)
        if hasattr(raw_data, "detach"):
            sem_map = raw_data.detach().cpu().numpy()
        else:
            sem_map = np.asarray(raw_data)

        sem_map = np.squeeze(sem_map)
        if sem_map.ndim != 2:
            return []

        if sem_map.shape[0] != h or sem_map.shape[1] != w:
            sem_map = cv2.resize(
                sem_map.astype(np.int32), (w, h), interpolation=cv2.INTER_NEAREST
            )

        if conf_map is not None:
            conf_arr = np.squeeze(np.asarray(conf_map, dtype=np.float32))
            if conf_arr.ndim != 2:
                conf_arr = None
            elif conf_arr.shape[0] != h or conf_arr.shape[1] != w:
                conf_arr = cv2.resize(conf_arr, (w, h), interpolation=cv2.INTER_LINEAR)
        else:
            conf_arr = None

        frame_area = float(max(1, w * h))
        min_area = max(300.0, frame_area * self.min_region_area_ratio)
        detections: list[dict[str, Any]] = []

        for cls_id in np.unique(sem_map):
            cls_int = int(cls_id)
            raw_name = (
                str(names.get(cls_int, cls_int))
                if isinstance(names, dict)
                else str(cls_int)
            )
            if raw_name.strip().lower() in IGNORED_CLASSES:
                continue

            binary = (sem_map == cls_int).astype(np.uint8) * 255
            contours, _ = cv2.findContours(
                binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )

            label = self._normalize_label(raw_name)
            for cnt in contours:
                area = cv2.contourArea(cnt)
                if area < min_area:
                    continue

                x, y, bw, bh = cv2.boundingRect(cnt)
                x1, y1 = max(0, x), max(0, y)
                x2, y2 = min(w - 1, x + bw), min(h - 1, y + bh)
                poly = self._simplify_polygon(cnt.reshape(-1, 2), w, h)
                coverage_pct = round((area / frame_area) * 100.0, 1)

                region_conf = 1.0
                if conf_arr is not None and bw > 0 and bh > 0:
                    roi_mask = np.zeros((bh, bw), dtype=np.uint8)
                    shifted_cnt = cnt - np.array([[[x, y]]], dtype=np.int32)
                    cv2.drawContours(roi_mask, [shifted_cnt], -1, 1, thickness=-1)
                    roi_conf = conf_arr[y : y + bh, x : x + bw]
                    vals = roi_conf[roi_mask > 0]
                    if vals.size > 0:
                        region_conf = round(float(vals.mean()), 3)

                detections.append(
                    {
                        "class": label,
                        "raw_class": raw_name,
                        "confidence": region_conf,
                        "coverage_pct": coverage_pct,
                        "is_semantic": True,
                        "bbox": [x1, y1, x2, y2],
                        "bbox_norm": [
                            round(x1 / w, 4),
                            round(y1 / h, 4),
                            round(x2 / w, 4),
                            round(y2 / h, 4),
                        ],
                        "mask_polygon": poly,
                    }
                )

        detections.sort(
            key=lambda d: (float(d.get("confidence") or 0.0), float(d.get("coverage_pct") or 0.0)),
            reverse=True,
        )
        return detections

    def infer(self, frame: np.ndarray) -> list[dict[str, Any]]:
        """Run inference and return detections with both mask_polygon and bbox."""
        if not self.model_loaded or frame is None:
            return []

        if self.backend == "rfdetr_semantic":
            return self._infer_rfdetr_semantic(frame)
        if self.backend == "rfdetr":
            return self._infer_rfdetr_instance(frame)
        if self.model is None:
            return []

        h, w = frame.shape[:2]
        device = 0 if self.cuda_available else "cpu"

        try:
            results = self.model.predict(
                source=frame,
                conf=self.conf_threshold,
                device=device,
                verbose=False,
            )
        except Exception as exc:
            print(f"[YOLO INFER ERROR] {exc}", flush=True)
            return []

        if not results:
            return []

        res = results[0]
        names = getattr(res, "names", None) or getattr(self.model, "names", {})

        sem_mask = getattr(res, "semantic_mask", None)
        if sem_mask is not None:
            return self._extract_semantic_detections(sem_mask, names, w, h)

        boxes = getattr(res, "boxes", None)
        masks = getattr(res, "masks", None)
        mask_polys = (
            masks.xy
            if (masks is not None and getattr(masks, "xy", None) is not None)
            else []
        )

        detections: list[dict[str, Any]] = []
        if boxes is not None and len(boxes) > 0:
            for idx, box in enumerate(boxes):
                cls_id = int(box.cls.item())
                raw_name = (
                    str(names.get(cls_id, cls_id))
                    if isinstance(names, dict)
                    else str(cls_id)
                )
                if raw_name.strip().lower() in IGNORED_CLASSES:
                    continue

                conf = round(float(box.conf.item()), 3)
                x1, y1, x2, y2 = [int(round(v)) for v in box.xyxy[0].tolist()]
                x1, y1 = max(0, min(w - 1, x1)), max(0, min(h - 1, y1))
                x2, y2 = max(0, min(w - 1, x2)), max(0, min(h - 1, y2))

                poly = (
                    self._simplify_polygon(mask_polys[idx], w, h)
                    if idx < len(mask_polys)
                    else []
                )
                if (x2 <= x1 or y2 <= y1) and poly:
                    bx, by, bw, bh = cv2.boundingRect(np.array(poly, dtype=np.int32))
                    x1, y1, x2, y2 = bx, by, bx + bw, by + bh

                detections.append(
                    {
                        "class": self._normalize_label(raw_name),
                        "raw_class": raw_name,
                        "confidence": conf,
                        "is_semantic": False,
                        "bbox": [x1, y1, x2, y2],
                        "bbox_norm": [
                            round(x1 / w, 4),
                            round(y1 / h, 4),
                            round(x2 / w, 4),
                            round(y2 / h, 4),
                        ],
                        "mask_polygon": poly,
                    }
                )

        return detections

    def draw_detections(
        self, frame: np.ndarray, detections: list[dict[str, Any]]
    ) -> np.ndarray:
        """Draw translucent segmentation masks, contour outlines, bounding boxes, and labels."""
        annotated = frame.copy()
        if not detections:
            return annotated

        has_any_mask = False
        overlay = annotated.copy()
        for det in detections:
            poly = det.get("mask_polygon")
            if poly and len(poly) >= 3:
                color = CLASS_COLORS_BGR.get(det.get("class", ""), DEFAULT_COLOR_BGR)
                pts = np.array(poly, dtype=np.int32).reshape(-1, 1, 2)
                cv2.fillPoly(overlay, [pts], color)
                has_any_mask = True

        if has_any_mask:
            cv2.addWeighted(
                overlay, self.mask_alpha, annotated, 1.0 - self.mask_alpha, 0, annotated
            )

        for det in detections:
            cls_label = str(det.get("class", "Object"))
            color = CLASS_COLORS_BGR.get(cls_label, DEFAULT_COLOR_BGR)

            poly = det.get("mask_polygon")
            if poly and len(poly) >= 3:
                pts = np.array(poly, dtype=np.int32).reshape(-1, 1, 2)
                cv2.polylines(
                    annotated, [pts], isClosed=True, color=color, thickness=2, lineType=cv2.LINE_AA
                )

            bbox = det.get("bbox")
            if bbox and len(bbox) == 4:
                x1, y1, x2, y2 = [int(v) for v in bbox]
                cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)

                conf_pct = int(round(float(det.get("confidence") or 0.0) * 100))
                if det.get("is_semantic"):
                    text = f"{cls_label} {conf_pct}% ({det.get('coverage_pct', 0.0):.1f}%)"
                else:
                    text = f"{cls_label} {conf_pct}%"

                (tw, th), baseline = cv2.getTextSize(
                    text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2
                )
                label_top = max(0, y1 - th - baseline - 6)
                cv2.rectangle(
                    annotated,
                    (x1, label_top),
                    (x1 + tw + 10, label_top + th + baseline + 6),
                    color,
                    -1,
                )
                cv2.putText(
                    annotated,
                    text,
                    (x1 + 5, label_top + th + 3),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    (255, 255, 255),
                    2,
                    cv2.LINE_AA,
                )

        return annotated