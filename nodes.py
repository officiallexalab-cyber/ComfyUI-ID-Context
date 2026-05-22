import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
import torch
from PIL import Image, ImageColor, ImageDraw, ImageFont, ImageOps

try:
    import folder_paths
except Exception:  # pragma: no cover - available inside ComfyUI
    folder_paths = None


CATEGORY = "ID Context"
HANDLE_RE = re.compile(r"[@\uff20][A-Za-z0-9_.\-\u4e00-\u9fff]+")
GENERIC_ASCII_HANDLE_RE = re.compile(r"[@\uff20][A-Za-z0-9_.\-]+")
DEFAULT_EXTENSIONS = ".png,.jpg,.jpeg,.webp,.bmp"


@dataclass
class IdRecord:
    raw: str
    handle: str
    user_id: str
    label: str
    source: str
    image: str = ""

    def to_dict(self) -> Dict[str, str]:
        return {
            "raw": self.raw,
            "handle": self.handle,
            "user_id": self.user_id,
            "label": self.label,
            "source": self.source,
            "image": self.image,
        }


def _normalize_token(value: Any) -> str:
    text = str(value or "").strip()
    text = text.strip(" \t\r\n,;，；、|")
    if text.startswith("\uff20"):
        text = "@" + text[1:]
    return text


def _key(value: Any) -> str:
    text = _normalize_token(value)
    if text.startswith("@"):
        text = text[1:]
    return text.strip().lower()


def _safe_file_stem(value: Any) -> str:
    text = _normalize_token(value)
    if text.startswith("@"):
        text = text[1:]
    return re.sub(r"[\\/:*?\"<>|\s]+", "_", text).strip("._")


def _split_id_list(text: str) -> List[str]:
    if not text:
        return []
    parts = re.split(r"[\n\r,，;；、|]+", text)
    out: List[str] = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        matches = HANDLE_RE.findall(part)
        if matches:
            out.extend(matches)
        else:
            out.extend(token for token in part.split() if token.strip())
    return [_normalize_token(x) for x in out if _normalize_token(x)]


def _parse_mentions(text: str, id_map: Optional[Dict[str, Dict[str, str]]] = None) -> List[str]:
    text = text or ""
    known_handles = set()
    for record in (id_map or {}).values():
        handle = _normalize_token(record.get("handle", ""))
        if handle.startswith("@"):
            known_handles.add(handle)

    hits: List[Tuple[int, str]] = []
    for handle in sorted(known_handles, key=len, reverse=True):
        start = 0
        while True:
            index = text.find(handle, start)
            if index < 0:
                break
            hits.append((index, handle))
            start = index + len(handle)

    for match in GENERIC_ASCII_HANDLE_RE.finditer(text):
        hits.append((match.start(), _normalize_token(match.group(0))))

    if hits:
        ordered: List[str] = []
        seen = set()
        for _, handle in sorted(hits, key=lambda item: item[0]):
            handle_key = _key(handle)
            if handle_key in seen:
                continue
            seen.add(handle_key)
            ordered.append(handle)
        return ordered

    return [_normalize_token(match) for match in HANDLE_RE.findall(text)]


def _parse_id_map_text(raw_json: str, source_name: str = "id_map_json") -> Dict[str, Dict[str, str]]:
    if not raw_json or not raw_json.strip():
        return {}
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{source_name} is not valid JSON: {exc}") from exc

    records: List[Dict[str, Any]] = []
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                records.append(item)
    elif isinstance(data, dict):
        for alias, value in data.items():
            if isinstance(value, dict):
                record = dict(value)
                record.setdefault("handle", alias)
                records.append(record)
            else:
                records.append({"handle": alias, "user_id": value})
    else:
        raise ValueError("id_map_json must be a JSON object or array.")

    mapped: Dict[str, Dict[str, str]] = {}
    for record in records:
        aliases = []
        for field in ("handle", "alias", "name", "label", "user_id", "id"):
            value = _normalize_token(record.get(field, ""))
            if value:
                aliases.append(value)
        if not aliases:
            continue

        handle = _normalize_token(record.get("handle") or record.get("alias") or aliases[0])
        user_id = _normalize_token(record.get("user_id") or record.get("id") or aliases[0])
        label = _normalize_token(record.get("label") or handle or user_id)
        image = str(record.get("image") or record.get("file") or record.get("path") or "")
        normalized = {
            "handle": handle,
            "user_id": user_id,
            "label": label,
            "image": image,
        }
        for alias in aliases:
            mapped[_key(alias)] = normalized
    return mapped


def _resolve_file_path(value: str) -> Path:
    text = str(value or "").strip()
    path = Path(os.path.expanduser(text))
    if path.is_absolute():
        return path
    input_path = _input_directory() / path
    if input_path.exists():
        return input_path
    return _plugin_directory() / path


def _load_id_map(raw_json: str = "", file_path: str = "") -> Dict[str, Dict[str, str]]:
    mapped: Dict[str, Dict[str, str]] = {}
    file_text = str(file_path or "").strip()
    if file_text:
        path = _resolve_file_path(file_text)
        if path.exists() and path.is_file():
            mapped.update(_parse_id_map_text(path.read_text(encoding="utf-8"), str(path)))

    mapped.update(_parse_id_map_text(raw_json or "{}", "id_map_json"))
    return mapped


def _record_for_token(token: str, source: str, id_map: Dict[str, Dict[str, str]]) -> IdRecord:
    raw = _normalize_token(token)
    mapped = id_map.get(_key(raw), {})
    handle = _normalize_token(mapped.get("handle") or (raw if raw.startswith("@") else ""))
    user_id = _normalize_token(mapped.get("user_id") or _key(raw) or raw)
    label = _normalize_token(mapped.get("label") or handle or raw)
    image = str(mapped.get("image") or "")
    return IdRecord(raw=raw, handle=handle, user_id=user_id, label=label, source=source, image=image)


def _dedupe_records(records: Iterable[IdRecord]) -> List[IdRecord]:
    seen = set()
    out: List[IdRecord] = []
    for record in records:
        dedupe_key = _key(record.user_id or record.handle or record.raw)
        if not dedupe_key or dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        out.append(record)
    return out


def _records_from_json(raw_json: str) -> List[IdRecord]:
    if not raw_json or not raw_json.strip():
        return []
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"ids_json is not valid JSON: {exc}") from exc
    if isinstance(data, dict):
        data = data.get("ids", [])
    if not isinstance(data, list):
        raise ValueError("ids_json must be a JSON list or an object with an ids list.")

    records: List[IdRecord] = []
    for item in data:
        if isinstance(item, str):
            records.append(IdRecord(raw=item, handle=item if item.startswith("@") else "", user_id=item, label=item, source="json"))
        elif isinstance(item, dict):
            raw = _normalize_token(item.get("raw") or item.get("handle") or item.get("user_id") or item.get("id") or "")
            if not raw:
                continue
            records.append(
                IdRecord(
                    raw=raw,
                    handle=_normalize_token(item.get("handle", "")),
                    user_id=_normalize_token(item.get("user_id") or item.get("id") or raw),
                    label=_normalize_token(item.get("label") or item.get("handle") or item.get("user_id") or raw),
                    source=str(item.get("source") or "json"),
                    image=str(item.get("image") or item.get("file") or item.get("path") or ""),
                )
            )
    return _dedupe_records(records)


def _merge_records_with_map(ids_json: str, id_map: Dict[str, Dict[str, str]]) -> List[IdRecord]:
    records = _records_from_json(ids_json)
    merged_records: List[IdRecord] = []
    for record in records:
        mapped = id_map.get(_key(record.user_id)) or id_map.get(_key(record.handle)) or id_map.get(_key(record.raw)) or {}
        if mapped:
            record = IdRecord(
                raw=record.raw,
                handle=record.handle or mapped.get("handle", ""),
                user_id=mapped.get("user_id", record.user_id),
                label=record.label or mapped.get("label", ""),
                source=record.source,
                image=record.image or mapped.get("image", ""),
            )
        merged_records.append(record)
    return _dedupe_records(merged_records)


def _input_directory() -> Path:
    if folder_paths is not None:
        try:
            return Path(folder_paths.get_input_directory())
        except Exception:
            pass
    return Path.cwd()


def _plugin_directory() -> Path:
    return Path(__file__).resolve().parent


def _resolve_directory(value: str) -> Path:
    text = str(value or "").strip()
    if not text:
        return _input_directory()
    path = Path(os.path.expanduser(text))
    if path.is_absolute():
        return path
    input_path = _input_directory() / path
    if input_path.exists():
        return input_path
    return _plugin_directory() / path


def _candidate_paths(
    record: IdRecord,
    id_dir: Path,
    filename_template: str,
    extensions: Sequence[str],
) -> List[Path]:
    values = {
        "raw": _safe_file_stem(record.raw),
        "handle": _safe_file_stem(record.handle or record.raw),
        "user_id": _safe_file_stem(record.user_id or record.raw),
        "label": _safe_file_stem(record.label or record.raw),
    }
    candidates: List[Path] = []

    if record.image:
        image_path = Path(os.path.expanduser(record.image))
        candidates.append(image_path if image_path.is_absolute() else id_dir / image_path)

    template = filename_template or "{user_id}.png"
    try:
        rendered = template.format(**values)
        if rendered:
            rendered_path = Path(rendered)
            candidates.append(rendered_path if rendered_path.is_absolute() else id_dir / rendered_path)
    except Exception:
        pass

    stems = []
    for value in (values["user_id"], values["handle"], values["raw"], values["label"]):
        if value and value not in stems:
            stems.append(value)
    for stem in stems:
        for ext in extensions:
            clean_ext = ext if ext.startswith(".") else "." + ext
            candidates.append(id_dir / f"{stem}{clean_ext}")
    return candidates


def _first_existing_path(paths: Sequence[Path]) -> Optional[Path]:
    for path in paths:
        if path.exists() and path.is_file():
            return path
    return None


def _resampling_filter() -> int:
    return getattr(getattr(Image, "Resampling", Image), "LANCZOS")


def _fit_image(image: Image.Image, width: int, height: int, fit_mode: str, background_color: str) -> Tuple[Image.Image, Image.Image]:
    image = image.convert("RGBA")
    width = max(1, int(width))
    height = max(1, int(height))
    bg = Image.new("RGBA", (width, height), ImageColor.getcolor(background_color or "#000000", "RGBA"))

    if fit_mode == "stretch":
        fitted = image.resize((width, height), _resampling_filter())
    elif fit_mode == "cover":
        fitted = ImageOps.fit(image, (width, height), method=_resampling_filter(), centering=(0.5, 0.5))
    else:
        fitted = ImageOps.contain(image, (width, height), method=_resampling_filter())
        x = (width - fitted.width) // 2
        y = (height - fitted.height) // 2
        bg.alpha_composite(fitted, (x, y))
        fitted = bg

    alpha = fitted.getchannel("A")
    rgb_bg = Image.new("RGBA", fitted.size, ImageColor.getcolor(background_color or "#000000", "RGBA"))
    rgb_bg.alpha_composite(fitted)
    return rgb_bg.convert("RGB"), alpha


def _image_to_rgb_and_alpha(image: Image.Image, background_color: str) -> Tuple[Image.Image, Image.Image]:
    image = ImageOps.exif_transpose(image).convert("RGBA")
    alpha = image.getchannel("A")
    rgb_bg = Image.new("RGBA", image.size, ImageColor.getcolor(background_color or "#000000", "RGBA"))
    rgb_bg.alpha_composite(image)
    return rgb_bg.convert("RGB"), alpha


def _pil_to_tensors(image: Image.Image, alpha: Image.Image) -> Tuple[torch.Tensor, torch.Tensor]:
    image_array = np.asarray(image).astype(np.float32) / 255.0
    mask_array = 1.0 - (np.asarray(alpha).astype(np.float32) / 255.0)
    return torch.from_numpy(image_array).unsqueeze(0), torch.from_numpy(mask_array).unsqueeze(0)


def _placeholder_image(label: str, width: int, height: int, background_color: str) -> Tuple[torch.Tensor, torch.Tensor]:
    image = Image.new("RGBA", (max(1, int(width)), max(1, int(height))), ImageColor.getcolor(background_color or "#202020", "RGBA"))
    alpha = Image.new("L", image.size, 255)
    return _pil_to_tensors(image.convert("RGB"), alpha)


def _resize_tensor_batch(images: torch.Tensor, width: int, height: int, fit_mode: str, background_color: str) -> torch.Tensor:
    if images is None:
        return images
    output: List[torch.Tensor] = []
    for index in range(images.shape[0]):
        arr = images[index].detach().cpu().numpy()
        arr = np.clip(arr * 255.0, 0, 255).astype(np.uint8)
        pil = Image.fromarray(arr, "RGB").convert("RGBA")
        fitted, _ = _fit_image(pil, width, height, fit_mode, background_color)
        tensor, _ = _pil_to_tensors(fitted, Image.new("L", fitted.size, 255))
        output.append(tensor)
    return torch.cat(output, dim=0)


def _tensor_to_pil(image: torch.Tensor, background_color: str) -> Image.Image:
    arr = image[:1][0].detach().cpu().numpy()
    arr = np.clip(arr * 255.0, 0, 255).astype(np.uint8)
    pil = Image.fromarray(arr, "RGB").convert("RGBA")
    rgb, _ = _image_to_rgb_and_alpha(pil, background_color)
    return rgb


def _make_raw_contact_sheet(images: Sequence[Image.Image], max_columns: int, gap: int, background_color: str) -> Image.Image:
    if not images:
        return Image.new("RGB", (1, 1), ImageColor.getcolor(background_color or "#000000", "RGB"))

    max_columns = max(1, min(int(max_columns), len(images)))
    gap = max(0, int(gap))
    rows = int(math.ceil(len(images) / max_columns))
    col_widths = [0 for _ in range(max_columns)]
    row_heights = [0 for _ in range(rows)]

    for index, image in enumerate(images):
        row = index // max_columns
        col = index % max_columns
        col_widths[col] = max(col_widths[col], image.width)
        row_heights[row] = max(row_heights[row], image.height)

    width = sum(col_widths) + gap * (max_columns - 1)
    height = sum(row_heights) + gap * (rows - 1)
    canvas = Image.new("RGB", (max(1, width), max(1, height)), ImageColor.getcolor(background_color or "#000000", "RGB"))

    y = 0
    for row in range(rows):
        x = 0
        for col in range(max_columns):
            index = row * max_columns + col
            if index >= len(images):
                break
            image = images[index]
            paste_x = x + (col_widths[col] - image.width) // 2
            paste_y = y + (row_heights[row] - image.height) // 2
            canvas.paste(image, (paste_x, paste_y))
            x += col_widths[col] + gap
        y += row_heights[row] + gap
    return canvas


def _font(size: int) -> ImageFont.ImageFont:
    try:
        return ImageFont.truetype("Arial.ttf", max(8, int(size)))
    except Exception:
        return ImageFont.load_default()


def _text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> Tuple[int, int]:
    try:
        left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
        return right - left, bottom - top
    except Exception:
        return draw.textsize(text, font=font)


def _draw_fit_text(
    draw: ImageDraw.ImageDraw,
    xy: Tuple[int, int],
    text: str,
    max_width: int,
    fill: str,
    preferred_size: int,
) -> None:
    font_size = max(8, int(preferred_size))
    font = _font(font_size)
    while font_size > 8 and _text_size(draw, text, font)[0] > max_width:
        font_size -= 1
        font = _font(font_size)
    draw.text(xy, text, fill=fill, font=font)


def _record_tile_label(record: Dict[str, str], image_index: int, label_mode: str) -> str:
    user_id = _normalize_token(record.get("user_id") or record.get("id") or "")
    handle = _prompt_handle(record.get("handle") or record.get("raw") or record.get("label") or user_id)
    label = _normalize_token(record.get("label") or "")

    if label_mode == "handle":
        return handle or user_id or label or f"Image{image_index}"
    if label_mode == "image_index_and_handle":
        return f"Image{image_index} {handle or user_id or label}".strip()
    return user_id or handle.lstrip("@") or label or f"Image{image_index}"


def _make_labeled_id_sheet(
    images: Sequence[Image.Image],
    records: Sequence[Dict[str, str]],
    first_image_index: int,
    max_columns: int,
    tile_width: int,
    tile_height: int,
    fit_mode: str,
    gap: int,
    label_height: int,
    label_mode: str,
    background_color: str,
    label_background_color: str,
    label_color: str,
) -> Image.Image:
    tile_width = max(1, int(tile_width))
    tile_height = max(1, int(tile_height))
    max_columns = max(1, int(max_columns))
    gap = max(0, int(gap))
    label_height = max(0, int(label_height))

    if not images:
        width = max(1, tile_width)
        height = max(1, label_height + min(tile_height, 160))
        canvas = Image.new("RGB", (width, height), ImageColor.getcolor(background_color or "#000000", "RGB"))
        draw = ImageDraw.Draw(canvas)
        if label_height > 0:
            draw.rectangle((0, 0, width, label_height), fill=label_background_color or "#111111")
        _draw_fit_text(draw, (12, max(8, label_height // 2 - 7)), "No ID anchors", width - 24, label_color or "#FFFFFF", 18)
        return canvas

    columns = min(max_columns, len(images))
    rows = int(math.ceil(len(images) / columns))
    cell_height = label_height + tile_height
    width = columns * tile_width + gap * (columns - 1)
    height = rows * cell_height + gap * (rows - 1)
    canvas = Image.new("RGB", (max(1, width), max(1, height)), ImageColor.getcolor(background_color or "#000000", "RGB"))
    draw = ImageDraw.Draw(canvas)

    for index, image in enumerate(images):
        row = index // columns
        col = index % columns
        x = col * (tile_width + gap)
        y = row * (cell_height + gap)
        record = records[index] if index < len(records) else {}
        image_index = first_image_index + index
        label = _record_tile_label(record, image_index, label_mode)

        if label_height > 0:
            draw.rectangle((x, y, x + tile_width, y + label_height), fill=label_background_color or "#111111")
            _draw_fit_text(draw, (x + 10, y + max(4, (label_height - 14) // 2)), label, tile_width - 20, label_color or "#FFFFFF", 18)

        fitted, _ = _fit_image(image, tile_width, tile_height, fit_mode, background_color)
        canvas.paste(fitted, (x, y + label_height))
        draw.rectangle((x, y, x + tile_width - 1, y + cell_height - 1), outline=label_color or "#FFFFFF", width=1)

    return canvas


def _load_raw_id_pils(
    ids_json: str,
    id_image_dir: str,
    id_map_file: str,
    id_map_json: str,
    filename_template: str,
    extensions: str,
    max_images: int,
    missing_mode: str,
    empty_slot_width: int,
    empty_slot_height: int,
    background_color: str,
) -> Tuple[List[Image.Image], List[Dict[str, str]], List[Dict[str, str]]]:
    id_map = _load_id_map(id_map_json, id_map_file)
    records = _merge_records_with_map(ids_json, id_map)[: max(0, int(max_images))]
    id_dir = _resolve_directory(id_image_dir)
    extension_list = [part.strip() for part in str(extensions or DEFAULT_EXTENSIONS).split(",") if part.strip()]

    images: List[Image.Image] = []
    loaded_records: List[Dict[str, str]] = []
    loaded_files: List[Dict[str, str]] = []

    for record in records:
        path = _first_existing_path(_candidate_paths(record, id_dir, filename_template, extension_list))
        if path is None:
            if missing_mode == "error":
                raise FileNotFoundError(f"No ID image found for {record.user_id} in {id_dir}")
            if missing_mode == "skip":
                continue
            image = Image.new(
                "RGB",
                (max(1, int(empty_slot_width)), max(1, int(empty_slot_height))),
                ImageColor.getcolor(background_color or "#000000", "RGB"),
            )
            file_value = ""
        else:
            with Image.open(path) as loaded_image:
                image, _ = _image_to_rgb_and_alpha(loaded_image, background_color)
            file_value = str(path)

        images.append(image)
        record_dict = record.to_dict()
        record_dict["loaded_file"] = file_value
        loaded_records.append(record_dict)
        loaded_files.append({"user_id": record.user_id, "file": file_value})

    return images, loaded_records, loaded_files


def _prompt_handle(value: str) -> str:
    token = _normalize_token(value)
    if not token:
        return ""
    return token if token.startswith("@") else f"@{token}"


def _record_prompt_handle(record: IdRecord) -> str:
    if record.handle:
        return _prompt_handle(record.handle)
    if record.raw and record.raw.startswith("@"):
        return _prompt_handle(record.raw)
    return _prompt_handle(record.user_id or record.label or record.raw)


def _build_prompt_text(
    records: Sequence[IdRecord],
    original_author: str,
    original_text: str,
    commenter: str,
    comment_text: str,
) -> str:
    lines = ["[Image1]\u662fbase_image"]
    for index, record in enumerate(records, start=2):
        lines.append(f"[Image{index}]\u662f{_record_prompt_handle(record)}\u7684user id anchor\u56fe")

    author = _prompt_handle(original_author)
    commenter_handle = _prompt_handle(commenter)
    lines.append(f"Original_Text_{author}:\u201c{original_text or ''}\u201d")
    lines.append(f"Comment_Text_{commenter_handle}:\u201c{comment_text or ''}\u201d")
    return "\n".join(lines)


def _build_sheet_prompt_text(
    records: Sequence[IdRecord],
    original_author: str,
    original_text: str,
    commenter: str,
    comment_text: str,
) -> str:
    lines = [
        "[Image1]\u662fbase_image\uff0c\u4e5f\u662f\u88ab\u8bc4\u8bba\u7684\u539f\u56fe\u3002",
        "[Image2]\u662fid_reference_sheet\uff0c\u5b83\u662f\u4e00\u5f20\u7531\u591a\u4e2a user id anchor \u56fe\u5757\u7ec4\u6210\u7684\u5408\u5e76\u56fe\u3002",
        "\u8bf7\u4e0d\u8981\u628a [Image2] \u7406\u89e3\u6210\u5355\u4e2a\u7528\u6237\uff1b[Image2] \u91cc\u9762\u5305\u542b\u591a\u4e2a\u5e26\u6587\u5b57\u6807\u7b7e\u7684 ID \u56fe\u5757\u3002",
    ]

    if records:
        lines.append("")
        lines.append("\u5728 [Image2] \u4e2d\uff1a")
        for record in records:
            tile_label = record.user_id or _key(record.handle or record.raw or record.label)
            lines.append(f'- \u6807\u8bb0\u4e3a "{tile_label}" \u7684\u56fe\u5757\uff0c\u662f {_record_prompt_handle(record)} \u7684 user id anchor \u56fe')
    else:
        lines.append("")
        lines.append("\u672c\u6b21 [Image2] \u4e2d\u6ca1\u6709\u9700\u8981\u4f7f\u7528\u7684 user id anchor \u56fe\u5757\u3002")

    author = _prompt_handle(original_author)
    commenter_handle = _prompt_handle(commenter)
    lines.append("")
    lines.append(f"Original_Text_{author}:\u201c{original_text or ''}\u201d")
    lines.append(f"Comment_Text_{commenter_handle}:\u201c{comment_text or ''}\u201d")
    return "\n".join(lines)


class IDContextResolver:
    CATEGORY = CATEGORY
    FUNCTION = "resolve"
    RETURN_TYPES = ("IMAGE", "STRING", "STRING", "INT", "STRING", "STRING")
    RETURN_NAMES = ("original_image", "ids_json", "ids_text", "id_count", "debug_json", "prompt_text")

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "original_image": ("IMAGE",),
                "original_author": ("STRING", {"default": "@gaga", "multiline": False}),
                "original_text": (
                    "STRING",
                    {
                        "default": "\u6211\u8981\u4f4f\u8fdb\u69b4\u83b2\u738b\u56fd",
                        "multiline": True,
                    },
                ),
                "original_author_has_open_id": ("BOOLEAN", {"default": True}),
                "original_open_ids": (
                    "STRING",
                    {
                        "default": "@gaga",
                        "multiline": True,
                    },
                ),
                "commenter": ("STRING", {"default": "@teng", "multiline": False}),
                "commenter_has_open_id": ("BOOLEAN", {"default": True}),
                "comment_text": (
                    "STRING",
                    {
                        "default": "\u8ba9 @alex \u548c @gaga \u62a2\u7740\u5403",
                        "multiline": True,
                    },
                ),
                "comment_mentions_override": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": True,
                    },
                ),
                "id_map_file": ("STRING", {"default": "id_images/id_map.json", "multiline": False}),
                "id_map_json": ("STRING", {"default": "{}", "multiline": True}),
            }
        }

    def resolve(
        self,
        original_image,
        original_author,
        original_text,
        original_author_has_open_id,
        original_open_ids,
        commenter,
        commenter_has_open_id,
        comment_text,
        comment_mentions_override,
        id_map_file,
        id_map_json,
    ):
        id_map = _load_id_map(id_map_json, id_map_file)
        records: List[IdRecord] = []

        original_tokens = _split_id_list(original_open_ids)
        if original_author_has_open_id and _normalize_token(original_author):
            original_tokens.insert(0, _normalize_token(original_author))
        for token in original_tokens:
            records.append(_record_for_token(token, "original", id_map))

        if commenter_has_open_id and _normalize_token(commenter):
            records.append(_record_for_token(commenter, "commenter", id_map))

        mention_tokens = _split_id_list(comment_mentions_override) if comment_mentions_override.strip() else _parse_mentions(comment_text, id_map)
        for token in mention_tokens:
            records.append(_record_for_token(token, "comment_mention", id_map))

        resolved = _dedupe_records(records)
        ids_json = json.dumps([record.to_dict() for record in resolved], ensure_ascii=False)
        ids_text = "\n".join(record.user_id for record in resolved)
        prompt_text = _build_prompt_text(resolved, original_author, original_text, commenter, comment_text)
        debug_json = json.dumps(
            {
                "original_tokens": original_tokens,
                "commenter": _normalize_token(commenter) if commenter_has_open_id else "",
                "mention_tokens": mention_tokens,
                "dedupe_basis": "user_id",
                "id_map_file": id_map_file,
            },
            ensure_ascii=False,
        )
        return (original_image, ids_json, ids_text, len(resolved), debug_json, prompt_text)


class IDContextResolverV2(IDContextResolver):
    FUNCTION = "resolve_v2"
    RETURN_TYPES = ("IMAGE", "STRING", "STRING", "INT", "STRING", "STRING", "STRING")
    RETURN_NAMES = (
        "original_image",
        "ids_json",
        "ids_text",
        "id_count",
        "debug_json",
        "legacy_prompt_text",
        "sheet_cast_input_text",
    )

    def resolve_v2(
        self,
        original_image,
        original_author,
        original_text,
        original_author_has_open_id,
        original_open_ids,
        commenter,
        commenter_has_open_id,
        comment_text,
        comment_mentions_override,
        id_map_file,
        id_map_json,
    ):
        original_image, ids_json, ids_text, id_count, debug_json, legacy_prompt_text = super().resolve(
            original_image,
            original_author,
            original_text,
            original_author_has_open_id,
            original_open_ids,
            commenter,
            commenter_has_open_id,
            comment_text,
            comment_mentions_override,
            id_map_file,
            id_map_json,
        )
        records = _records_from_json(ids_json)
        sheet_cast_input_text = _build_sheet_prompt_text(records, original_author, original_text, commenter, comment_text)
        return (
            original_image,
            ids_json,
            ids_text,
            id_count,
            debug_json,
            legacy_prompt_text,
            sheet_cast_input_text,
        )


class IDReferenceImageLoader:
    CATEGORY = CATEGORY
    FUNCTION = "load"
    RETURN_TYPES = ("IMAGE", "MASK", "STRING", "STRING", "INT")
    RETURN_NAMES = ("id_images", "id_masks", "loaded_ids_json", "loaded_files_json", "loaded_count")

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "original_image": ("IMAGE",),
                "ids_json": ("STRING", {"default": "[]", "multiline": True}),
                "id_image_dir": ("STRING", {"default": "id_images", "multiline": False}),
                "id_map_file": ("STRING", {"default": "id_images/id_map.json", "multiline": False}),
                "id_map_json": ("STRING", {"default": "{}", "multiline": True}),
                "filename_template": ("STRING", {"default": "{user_id}.png", "multiline": False}),
                "extensions": ("STRING", {"default": DEFAULT_EXTENSIONS, "multiline": False}),
                "max_images": ("INT", {"default": 8, "min": 1, "max": 64, "step": 1}),
                "width": ("INT", {"default": 512, "min": 1, "max": 4096, "step": 8}),
                "height": ("INT", {"default": 512, "min": 1, "max": 4096, "step": 8}),
                "fit_mode": (["contain", "cover", "stretch"], {"default": "contain"}),
                "missing_mode": (["placeholder", "error", "skip"], {"default": "placeholder"}),
                "background_color": ("STRING", {"default": "#000000", "multiline": False}),
            }
        }

    def load(
        self,
        original_image,
        ids_json,
        id_image_dir,
        id_map_file,
        id_map_json,
        filename_template,
        extensions,
        max_images,
        width,
        height,
        fit_mode,
        missing_mode,
        background_color,
    ):
        id_map = _load_id_map(id_map_json, id_map_file)
        records = _merge_records_with_map(ids_json, id_map)[: max(1, int(max_images))]

        id_dir = _resolve_directory(id_image_dir)
        extension_list = [part.strip() for part in str(extensions or DEFAULT_EXTENSIONS).split(",") if part.strip()]
        images: List[torch.Tensor] = []
        masks: List[torch.Tensor] = []
        loaded_records: List[Dict[str, str]] = []
        loaded_files: List[Dict[str, str]] = []

        original_pil = _tensor_to_pil(original_image, background_color).convert("RGBA")
        original_fitted, original_alpha = _fit_image(original_pil, width, height, fit_mode, background_color)
        original_tensor, original_mask = _pil_to_tensors(original_fitted, original_alpha)
        images.append(original_tensor)
        masks.append(original_mask)

        for record in records:
            path = _first_existing_path(_candidate_paths(record, id_dir, filename_template, extension_list))
            if path is None:
                if missing_mode == "error":
                    raise FileNotFoundError(f"No ID image found for {record.user_id} in {id_dir}")
                if missing_mode == "skip":
                    continue
                image_tensor, mask_tensor = _placeholder_image(record.user_id, width, height, background_color)
                file_value = ""
            else:
                with Image.open(path) as image:
                    fitted, alpha = _fit_image(image, width, height, fit_mode, background_color)
                image_tensor, mask_tensor = _pil_to_tensors(fitted, alpha)
                file_value = str(path)

            images.append(image_tensor)
            masks.append(mask_tensor)
            record_dict = record.to_dict()
            record_dict["loaded_file"] = file_value
            loaded_records.append(record_dict)
            loaded_files.append({"user_id": record.user_id, "file": file_value})

        if not images:
            image_tensor, mask_tensor = _placeholder_image("empty", width, height, background_color)
            images.append(image_tensor)
            masks.append(mask_tensor)

        batch = torch.cat(images, dim=0)
        mask_batch = torch.cat(masks, dim=0)
        return (
            batch,
            mask_batch,
            json.dumps(loaded_records, ensure_ascii=False),
            json.dumps(loaded_files, ensure_ascii=False),
            len(loaded_records),
        )


class IDReferenceImageSlotLoader:
    CATEGORY = CATEGORY
    FUNCTION = "load_slots"
    RETURN_TYPES = ("IMAGE", "IMAGE", "IMAGE", "IMAGE", "IMAGE", "IMAGE", "IMAGE", "IMAGE", "STRING", "STRING", "INT")
    RETURN_NAMES = (
        "id_image_1",
        "id_image_2",
        "id_image_3",
        "id_image_4",
        "id_image_5",
        "id_image_6",
        "id_image_7",
        "id_image_8",
        "loaded_ids_json",
        "loaded_files_json",
        "loaded_count",
    )

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "ids_json": ("STRING", {"default": "[]", "multiline": True}),
                "id_image_dir": ("STRING", {"default": "id_images", "multiline": False}),
                "id_map_file": ("STRING", {"default": "id_images/id_map.json", "multiline": False}),
                "id_map_json": ("STRING", {"default": "{}", "multiline": True}),
                "filename_template": ("STRING", {"default": "{user_id}.png", "multiline": False}),
                "extensions": ("STRING", {"default": DEFAULT_EXTENSIONS, "multiline": False}),
                "max_images": ("INT", {"default": 8, "min": 1, "max": 8, "step": 1}),
                "missing_mode": (["placeholder", "error", "skip"], {"default": "placeholder"}),
                "empty_slot_width": ("INT", {"default": 1, "min": 1, "max": 4096, "step": 1}),
                "empty_slot_height": ("INT", {"default": 1, "min": 1, "max": 4096, "step": 1}),
                "background_color": ("STRING", {"default": "#000000", "multiline": False}),
            }
        }

    def load_slots(
        self,
        ids_json,
        id_image_dir,
        id_map_file,
        id_map_json,
        filename_template,
        extensions,
        max_images,
        missing_mode,
        empty_slot_width,
        empty_slot_height,
        background_color,
    ):
        id_map = _load_id_map(id_map_json, id_map_file)
        records = _merge_records_with_map(ids_json, id_map)[: min(8, max(1, int(max_images)))]
        id_dir = _resolve_directory(id_image_dir)
        extension_list = [part.strip() for part in str(extensions or DEFAULT_EXTENSIONS).split(",") if part.strip()]

        slot_images: List[torch.Tensor] = []
        loaded_records: List[Dict[str, str]] = []
        loaded_files: List[Dict[str, str]] = []

        for record in records:
            path = _first_existing_path(_candidate_paths(record, id_dir, filename_template, extension_list))
            if path is None:
                if missing_mode == "error":
                    raise FileNotFoundError(f"No ID image found for {record.user_id} in {id_dir}")
                if missing_mode == "skip":
                    continue
                image_tensor, _ = _placeholder_image(record.user_id, empty_slot_width, empty_slot_height, background_color)
                file_value = ""
            else:
                with Image.open(path) as image:
                    raw_image, alpha = _image_to_rgb_and_alpha(image, background_color)
                image_tensor, _ = _pil_to_tensors(raw_image, alpha)
                file_value = str(path)

            slot_images.append(image_tensor)
            record_dict = record.to_dict()
            record_dict["loaded_file"] = file_value
            loaded_records.append(record_dict)
            loaded_files.append({"user_id": record.user_id, "file": file_value})

        while len(slot_images) < 8:
            image_tensor, _ = _placeholder_image("empty", empty_slot_width, empty_slot_height, background_color)
            slot_images.append(image_tensor)

        return (
            *slot_images[:8],
            json.dumps(loaded_records, ensure_ascii=False),
            json.dumps(loaded_files, ensure_ascii=False),
            len(loaded_records),
        )


class IDRawImageSummary:
    CATEGORY = CATEGORY
    FUNCTION = "summarize"
    RETURN_TYPES = ("IMAGE", "STRING", "STRING", "INT")
    RETURN_NAMES = ("raw_summary_image", "loaded_ids_json", "loaded_files_json", "image_count")

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "original_image": ("IMAGE",),
                "ids_json": ("STRING", {"default": "[]", "multiline": True}),
                "id_image_dir": ("STRING", {"default": "id_images", "multiline": False}),
                "id_map_file": ("STRING", {"default": "id_images/id_map.json", "multiline": False}),
                "id_map_json": ("STRING", {"default": "{}", "multiline": True}),
                "filename_template": ("STRING", {"default": "{user_id}.png", "multiline": False}),
                "extensions": ("STRING", {"default": DEFAULT_EXTENSIONS, "multiline": False}),
                "max_id_images": ("INT", {"default": 8, "min": 1, "max": 64, "step": 1}),
                "include_original": ("BOOLEAN", {"default": True}),
                "max_columns": ("INT", {"default": 3, "min": 1, "max": 8, "step": 1}),
                "gap": ("INT", {"default": 8, "min": 0, "max": 256, "step": 1}),
                "missing_mode": (["placeholder", "error", "skip"], {"default": "placeholder"}),
                "placeholder_width": ("INT", {"default": 1, "min": 1, "max": 4096, "step": 1}),
                "placeholder_height": ("INT", {"default": 1, "min": 1, "max": 4096, "step": 1}),
                "background_color": ("STRING", {"default": "#000000", "multiline": False}),
            }
        }

    def summarize(
        self,
        original_image,
        ids_json,
        id_image_dir,
        id_map_file,
        id_map_json,
        filename_template,
        extensions,
        max_id_images,
        include_original,
        max_columns,
        gap,
        missing_mode,
        placeholder_width,
        placeholder_height,
        background_color,
    ):
        id_images, loaded_records, loaded_files = _load_raw_id_pils(
            ids_json,
            id_image_dir,
            id_map_file,
            id_map_json,
            filename_template,
            extensions,
            max_id_images,
            missing_mode,
            placeholder_width,
            placeholder_height,
            background_color,
        )
        images: List[Image.Image] = []
        if include_original:
            images.append(_tensor_to_pil(original_image, background_color))
        images.extend(id_images)

        summary = _make_raw_contact_sheet(images, max_columns, gap, background_color)
        summary_tensor, _ = _pil_to_tensors(summary, Image.new("L", summary.size, 255))
        return (
            summary_tensor,
            json.dumps(loaded_records, ensure_ascii=False),
            json.dumps(loaded_files, ensure_ascii=False),
            len(images),
        )


class IDReferenceImageSheetLoader:
    CATEGORY = CATEGORY
    FUNCTION = "load_sheet"
    RETURN_TYPES = ("IMAGE", "IMAGE", "MASK", "STRING", "STRING", "STRING", "STRING", "INT")
    RETURN_NAMES = (
        "base_image",
        "id_sheet_image",
        "id_sheet_mask",
        "cast_input_text",
        "legacy_cast_input_text",
        "loaded_ids_json",
        "loaded_files_json",
        "loaded_count",
    )

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "original_image": ("IMAGE",),
                "ids_json": ("STRING", {"default": "[]", "multiline": True}),
                "cast_prompt_text": ("STRING", {"default": "", "multiline": True}),
                "id_image_dir": ("STRING", {"default": "id_images", "multiline": False}),
                "id_map_file": ("STRING", {"default": "id_images/id_map.json", "multiline": False}),
                "id_map_json": ("STRING", {"default": "{}", "multiline": True}),
                "filename_template": ("STRING", {"default": "{user_id}.png", "multiline": False}),
                "extensions": ("STRING", {"default": DEFAULT_EXTENSIONS, "multiline": False}),
                "max_id_images": ("INT", {"default": 4, "min": 0, "max": 4, "step": 1}),
                "max_columns": ("INT", {"default": 2, "min": 1, "max": 4, "step": 1}),
                "tile_width": ("INT", {"default": 512, "min": 64, "max": 2048, "step": 8}),
                "tile_height": ("INT", {"default": 512, "min": 64, "max": 2048, "step": 8}),
                "fit_mode": (["contain", "cover", "stretch"], {"default": "contain"}),
                "gap": ("INT", {"default": 12, "min": 0, "max": 128, "step": 1}),
                "label_height": ("INT", {"default": 44, "min": 0, "max": 128, "step": 1}),
                "tile_label_mode": (["user_id", "handle", "image_index_and_handle"], {"default": "user_id"}),
                "missing_mode": (["placeholder", "error", "skip"], {"default": "placeholder"}),
                "background_color": ("STRING", {"default": "#FFFFFF", "multiline": False}),
                "label_background_color": ("STRING", {"default": "#111111", "multiline": False}),
                "label_color": ("STRING", {"default": "#FFFFFF", "multiline": False}),
            }
        }

    def load_sheet(
        self,
        original_image,
        ids_json,
        cast_prompt_text,
        id_image_dir,
        id_map_file,
        id_map_json,
        filename_template,
        extensions,
        max_id_images,
        max_columns,
        tile_width,
        tile_height,
        fit_mode,
        gap,
        label_height,
        tile_label_mode,
        missing_mode,
        background_color,
        label_background_color,
        label_color,
    ):
        id_images, loaded_records, loaded_files = _load_raw_id_pils(
            ids_json,
            id_image_dir,
            id_map_file,
            id_map_json,
            filename_template,
            extensions,
            max_id_images,
            missing_mode,
            tile_width,
            tile_height,
            background_color,
        )
        id_sheet = _make_labeled_id_sheet(
            id_images,
            loaded_records,
            2,
            max_columns,
            tile_width,
            tile_height,
            fit_mode,
            gap,
            label_height,
            tile_label_mode,
            background_color,
            label_background_color,
            label_color,
        )
        id_sheet_tensor, id_sheet_mask = _pil_to_tensors(id_sheet, Image.new("L", id_sheet.size, 255))

        legacy_prompt = str(cast_prompt_text or "").strip()
        if not legacy_prompt:
            lines = ["[Image1]\u662fbase_image"]
            for index, record in enumerate(loaded_records, start=2):
                lines.append(f"[Image{index}]\u662f{_prompt_handle(record.get('handle') or record.get('raw') or record.get('user_id') or record.get('label'))}\u7684user id anchor\u56fe")
            legacy_prompt = "\n".join(lines)

        if loaded_records:
            legend_lines = [
                "\u6ce8\u610f\uff1a\u5b9e\u9645\u8f93\u5165\u7684 ID \u56fe\u662f\u4e00\u5f20\u62fc\u56fe\uff0c\u8bf7\u6309\u62fc\u56fe\u4e0a\u65b9\u6807\u7b7e\u8bc6\u522b\u6bcf\u4e2a user id anchor\u3002",
            ]
            for index, record in enumerate(loaded_records, start=2):
                handle = _prompt_handle(record.get("handle") or record.get("raw") or record.get("user_id") or record.get("label"))
                tile_label = _record_tile_label(record, index, tile_label_mode)
                legend_lines.append(f"[Image{index}]\u662f ID \u62fc\u56fe\u4e2d\u6807\u8bb0\u4e3a {tile_label} \u7684user id anchor\u56fe\uff0c\u8be5\u7528\u6237\u662f {handle}")
            cast_input_text = "\n".join(legend_lines + ["", legacy_prompt])
        else:
            cast_input_text = "\u6ce8\u610f\uff1a\u672c\u6b21\u6ca1\u6709\u9700\u8981\u989d\u5916\u8f93\u5165\u7684 user id anchor \u56fe\u3002\n\n" + legacy_prompt

        return (
            original_image,
            id_sheet_tensor,
            id_sheet_mask,
            cast_input_text,
            legacy_prompt,
            json.dumps(loaded_records, ensure_ascii=False),
            json.dumps(loaded_files, ensure_ascii=False),
            len(loaded_records),
        )


def _sheet_v2_context_text(
    loaded_records: Sequence[Dict[str, str]],
    tile_label_mode: str,
    resolved_prompt_text: str,
) -> str:
    lines = [
        "[Image1]\u662fbase_image\uff0c\u4e5f\u662f\u88ab\u8bc4\u8bba\u7684\u539f\u56fe\u3002",
        "[Image2]\u662fid_reference_sheet\uff0c\u5b83\u662f\u4e00\u5f20\u7531\u591a\u4e2a user id anchor \u56fe\u5757\u7ec4\u6210\u7684\u5408\u5e76\u56fe\u3002",
        "\u8bf7\u4e0d\u8981\u628a [Image2] \u7406\u89e3\u6210\u5355\u4e2a\u7528\u6237\uff1b[Image2] \u91cc\u9762\u5305\u542b\u591a\u4e2a\u5e26\u6587\u5b57\u6807\u7b7e\u7684 ID \u56fe\u5757\u3002",
    ]

    if loaded_records:
        lines.append("")
        lines.append("\u5728 [Image2] \u4e2d\uff1a")
        for record in loaded_records:
            handle = _prompt_handle(record.get("handle") or record.get("raw") or record.get("user_id") or record.get("label"))
            tile_label = _record_tile_label(record, 0, tile_label_mode)
            lines.append(f'- \u6807\u8bb0\u4e3a "{tile_label}" \u7684\u56fe\u5757\uff0c\u662f {handle} \u7684 user id anchor \u56fe')
    else:
        lines.append("")
        lines.append("\u672c\u6b21 [Image2] \u4e2d\u6ca1\u6709\u9700\u8981\u4f7f\u7528\u7684 user id anchor \u56fe\u5757\u3002")

    context_lines = []
    for raw_line in str(resolved_prompt_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if re.match(r"^\[Image\d+\]", line):
            continue
        context_lines.append(line)

    if context_lines:
        lines.append("")
        lines.extend(context_lines)
    return "\n".join(lines)


class IDReferenceImageSheetV2Loader:
    CATEGORY = CATEGORY
    FUNCTION = "load_sheet_v2"
    RETURN_TYPES = ("IMAGE", "IMAGE", "MASK", "STRING", "STRING", "INT")
    RETURN_NAMES = (
        "base_image",
        "id_reference_sheet",
        "id_reference_sheet_mask",
        "loaded_ids_json",
        "loaded_files_json",
        "loaded_count",
    )

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "original_image": ("IMAGE",),
                "ids_json": ("STRING", {"default": "[]", "multiline": True}),
                "id_image_dir": ("STRING", {"default": "id_images", "multiline": False}),
                "id_map_file": ("STRING", {"default": "id_images/id_map.json", "multiline": False}),
                "id_map_json": ("STRING", {"default": "{}", "multiline": True}),
                "filename_template": ("STRING", {"default": "{user_id}.png", "multiline": False}),
                "extensions": ("STRING", {"default": DEFAULT_EXTENSIONS, "multiline": False}),
                "max_id_images": ("INT", {"default": 4, "min": 0, "max": 4, "step": 1}),
                "max_columns": ("INT", {"default": 2, "min": 1, "max": 4, "step": 1}),
                "tile_width": ("INT", {"default": 512, "min": 64, "max": 2048, "step": 8}),
                "tile_height": ("INT", {"default": 512, "min": 64, "max": 2048, "step": 8}),
                "fit_mode": (["contain", "cover", "stretch"], {"default": "contain"}),
                "gap": ("INT", {"default": 12, "min": 0, "max": 128, "step": 1}),
                "label_height": ("INT", {"default": 44, "min": 0, "max": 128, "step": 1}),
                "tile_label_mode": (["user_id", "handle"], {"default": "user_id"}),
                "missing_mode": (["placeholder", "error", "skip"], {"default": "placeholder"}),
                "background_color": ("STRING", {"default": "#FFFFFF", "multiline": False}),
                "label_background_color": ("STRING", {"default": "#111111", "multiline": False}),
                "label_color": ("STRING", {"default": "#FFFFFF", "multiline": False}),
            }
        }

    def load_sheet_v2(
        self,
        original_image,
        ids_json,
        id_image_dir,
        id_map_file,
        id_map_json,
        filename_template,
        extensions,
        max_id_images,
        max_columns,
        tile_width,
        tile_height,
        fit_mode,
        gap,
        label_height,
        tile_label_mode,
        missing_mode,
        background_color,
        label_background_color,
        label_color,
    ):
        id_images, loaded_records, loaded_files = _load_raw_id_pils(
            ids_json,
            id_image_dir,
            id_map_file,
            id_map_json,
            filename_template,
            extensions,
            max_id_images,
            missing_mode,
            tile_width,
            tile_height,
            background_color,
        )
        id_sheet = _make_labeled_id_sheet(
            id_images,
            loaded_records,
            2,
            max_columns,
            tile_width,
            tile_height,
            fit_mode,
            gap,
            label_height,
            tile_label_mode,
            background_color,
            label_background_color,
            label_color,
        )
        id_sheet_tensor, id_sheet_mask = _pil_to_tensors(id_sheet, Image.new("L", id_sheet.size, 255))

        return (
            original_image,
            id_sheet_tensor,
            id_sheet_mask,
            json.dumps(loaded_records, ensure_ascii=False),
            json.dumps(loaded_files, ensure_ascii=False),
            len(loaded_records),
        )


class IDInputImagePack:
    CATEGORY = CATEGORY
    FUNCTION = "pack"
    RETURN_TYPES = ("IMAGE", "IMAGE", "IMAGE", "INT")
    RETURN_NAMES = ("packed_images", "original_image", "id_images", "packed_count")

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "original_image": ("IMAGE",),
                "id_images": ("IMAGE",),
                "include_original": ("BOOLEAN", {"default": True}),
                "width": ("INT", {"default": 512, "min": 1, "max": 4096, "step": 8}),
                "height": ("INT", {"default": 512, "min": 1, "max": 4096, "step": 8}),
                "fit_mode": (["contain", "cover", "stretch"], {"default": "contain"}),
                "background_color": ("STRING", {"default": "#000000", "multiline": False}),
            }
        }

    def pack(self, original_image, id_images, include_original, width, height, fit_mode, background_color):
        resized_ids = _resize_tensor_batch(id_images, width, height, fit_mode, background_color)
        if include_original:
            resized_original = _resize_tensor_batch(original_image[:1], width, height, fit_mode, background_color)
            packed = torch.cat([resized_original, resized_ids], dim=0)
        else:
            resized_original = original_image
            packed = resized_ids
        return (packed, resized_original, resized_ids, int(packed.shape[0]))


NODE_CLASS_MAPPINGS = {
    "IDContextResolver": IDContextResolver,
    "IDContextResolverV2": IDContextResolverV2,
    "IDReferenceImageLoader": IDReferenceImageLoader,
    "IDReferenceImageSheetLoader": IDReferenceImageSheetLoader,
    "IDReferenceImageSheetV2Loader": IDReferenceImageSheetV2Loader,
    "IDInputImagePack": IDInputImagePack,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "IDContextResolver": "Resolve Required IDs",
    "IDContextResolverV2": "Resolve Required IDs V2",
    "IDReferenceImageLoader": "Load Required ID Images",
    "IDReferenceImageSheetLoader": "Load ID Image Sheet",
    "IDReferenceImageSheetV2Loader": "Load ID Reference Sheet V2",
    "IDInputImagePack": "Pack Original + ID Images",
}
