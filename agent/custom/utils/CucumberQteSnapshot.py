"""Persist one manually requested, input-free two-slot QTE sample."""
import json
from math import isfinite
from pathlib import Path
from numbers import Real
import shutil

from PIL import Image


SLOTS = (
    ("小黄瓜测试-标定-1-共享-ready", (1153, 234, 107, 100)),
    ("小黄瓜测试-标定-2-共享-ready", (1153, 336, 107, 100)),
)
TEMPLATE_DIR = "cucumber-qte-observe/qte-arc-ready/"


def _search_roi(params, capture_roi):
    """The matcher can scan any template-sized subrect of the saved slot."""
    rx, ry, rw, rh = capture_roi
    roi = params.get("roi")
    if (not isinstance(roi, (list, tuple)) or len(roi) != 4
            or any(type(value) is not int for value in roi)):
        raise ValueError("识别 ROI 必须是四个整数 [x,y,w,h]")
    x, y, w, h = roi
    if w < 8 or h < 25:
        raise ValueError(f"识别 ROI {list(roi)} 放不下 8×25 模板")
    if not (rx <= x and ry <= y and x + w <= rx + rw and y + h <= ry + rh):
        raise ValueError(f"识别 ROI {list(roi)} 必须在 F9 保存框 {list(capture_roi)} 内")
    return list(roi)


def validate_nodes(context, image_root):
    """Catch bad installs before starting the hotkey or live scan."""
    for name, roi in SLOTS:
        try:
            node = context.get_node_data(name)
            recognition = node["recognition"]
            params = recognition["param"]
            if not node.get("enabled", True) or recognition["type"] != "TemplateMatch":
                raise ValueError("节点未启用或不是 TemplateMatch")
            _search_roi(params, roi)
            if params.get("green_mask") is not True:
                raise ValueError("未启用 green_mask")
            names = params["template"]
            names = [names] if isinstance(names, str) else names
            if not isinstance(names, list) or not names or any(
                not isinstance(p, str) or not p.startswith(TEMPLATE_DIR)
                or Path(p).name != p[len(TEMPLATE_DIR):] or not p.endswith(".png")
                for p in names
            ):
                raise ValueError("模板路径不在本补丁目录")
            scores = params.get("threshold")
            scores = [scores] if isinstance(scores, Real) else scores
            if not isinstance(scores, list) or len(scores) not in (1, len(names)) or any(
                not isinstance(t, Real) or isinstance(t, bool) or not 0 < t <= 1
                for t in scores
            ):
                raise ValueError("阈值与模板配置不符")
            for path in names:
                with Image.open(Path(image_root) / path) as image:
                    rgb = image.convert("RGB")
                    if rgb.size != (8, 25):
                        raise ValueError(f"模板不是 8×25 或遮罩有误：{path}")
                    pixels = list(rgb.getdata())
                    if not 0 < pixels.count((0, 255, 0)) < len(pixels):
                        raise ValueError(f"缺少纯绿遮罩或有效内容：{path}")
        except (KeyError, TypeError, AttributeError, OSError, RuntimeError, ValueError) as exc:
            raise ValueError(f"{name}：{exc}") from exc


def _item(value):
    if value is None:
        return None
    score = float(value.score)
    return {"box": list(value.box), "score": score} if isfinite(score) else None


def _probe(context, name, frame):
    params = context.get_node_data(name)["recognition"]["param"]
    record = {
        "node": name, "roi": params["roi"], "templates": params["template"],
        "thresholds": params.get("threshold"), "hit": None, "best_score": None,
        "best_passing": None, "all_results": [], "reco_id": None,
    }
    try:
        result = context.run_recognition(name, frame)
        if result is None:
            record["error"] = "Maa 未返回识别详情"
            return record
        candidates = [item for value in result.all_results if (item := _item(value)) is not None]
        record.update(
            hit=result.hit,
            best_score=max((item["score"] for item in candidates), default=None),
            best_passing=_item(result.best_result),
            all_results=candidates,
            reco_id=result.reco_id,
        )
    except (AttributeError, TypeError, ValueError, RuntimeError, OSError) as exc:
        record["error"] = f"Maa 读取识别详情失败：{type(exc).__name__}"
    return record


LOG_NAME = "cucumber-qte-samples.log"


def append_log(output_root, record):
    """One complete UTF-8 line per F9; do not truncate older sessions."""
    parts = []
    for index, slot in enumerate(record.get("slots", []), 1):
        def show(kind):
            node = slot[kind]
            score = "无候选" if node["best_score"] is None else f"{node['best_score']:.6f}"
            hit = {True: "命中", False: "未命中", None: "不可用"}[node["hit"]]
            return f"{kind.upper()}={score}({hit})"
        parts.append(f"槽{index} {show('ready')} {slot['cue']}")
    status = {"saved": "已采样", "cancelled": "已取消", "failed": "失败"}[record["status"]]
    detail = json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    line = f"{record['pressed_at']} | F9 {record['id']} | {status}"
    if parts:
        line += " | " + " | ".join(parts)
    with (Path(output_root) / LOG_NAME).open("a", encoding="utf-8") as stream:
        stream.write(line + " | " + detail + "\n")


def probe_slots(context, frame, stopped):
    if (getattr(frame, "ndim", None) != 3 or frame.shape[:2] != (720, 1280)
            or frame.shape[2] not in (3, 4) or frame.dtype.name != "uint8"):
        raise ValueError("Maa 截图不是 1280×720 的 8 位彩色图")
    slots = []
    for index, (name, roi) in enumerate(SLOTS, 1):
        if stopped():
            return None
        ready = _probe(context, name, frame)
        try:
            search_roi = _search_roi(ready, roi)
        except ValueError as exc:
            raise ValueError(f"槽 {index}：{exc}") from exc
        hit = ready["hit"]
        cue = "READY" if hit is True else "NO_HIT" if hit is False else "UNKNOWN"
        slots.append({"roi": list(roi), "search_roi": search_roi, "image": f"slot{index}.png",
                      "ready": ready, "cue": cue})
    return None if stopped() else slots


def save_sample(context, frame, output_root, sample_id, captured_at, stopped, *, observed=None):
    """Save scores from this frame, reusing an input mode's recognition when supplied."""
    slots = probe_slots(context, frame, stopped) if observed is None else observed
    if slots is None or stopped():
        return None

    report = {"captured_at": captured_at.isoformat(timespec="milliseconds"), "frame_size": [1280, 720], "slots": slots}
    root = Path(output_root)
    final = root / sample_id
    temporary = root / (".partial_" + sample_id)
    temporary.mkdir()
    try:
        for slot in slots:
            x, y, w, h = slot["roi"]
            # Maa returns OpenCV BGR/BGRA. PNG stores original pixels as RGB;
            # no resizing, annotation, screenshot overlay or full frame.
            crop = frame[y:y+h, x:x+w, :3][:, :, ::-1]
            Image.fromarray(crop).save(temporary / slot["image"], format="PNG")
        if stopped():
            return None
        temporary.rename(final)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    report["image_dir"] = sample_id
    return report
