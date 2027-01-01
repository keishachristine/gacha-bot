from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PIL import Image


ELEMENT_COLORS = {
    "Neutral": (185, 190, 200),
    "Fire": (235, 95, 65),
    "Ice": (95, 200, 240),
    "Lightning": (175, 105, 235),
    "Wind": (85, 210, 160),
    "Dark": (115, 105, 240),
    "Light": (240, 200, 80),
}


def _pillow_modules():
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise RuntimeError("Pillow is required to render character cards.") from exc
    return Image, ImageDraw, ImageFont


def load_font(size: int):
    _, _, ImageFont = _pillow_modules()
    for path in (
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
        "arialbd.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def load_element_frames(
    elements: set[str],
    frame_dir: Path | None = None,
) -> dict[str, bytes]:
    if frame_dir is None:
        frame_dir = Path(__file__).parent / "assets" / "frames"

    frames = {}
    for element in elements:
        if element not in ELEMENT_COLORS:
            continue
        frame_path = next(
            (
                frame_dir / f"{element.lower()}{extension}"
                for extension in (".webp", ".png")
                if (frame_dir / f"{element.lower()}{extension}").is_file()
            ),
            None,
        )
        if frame_path is None:
            continue
        try:
            frames[element] = frame_path.read_bytes()
        except OSError as exc:
            print(f"[Portrait] Failed to read {element} frame {frame_path}: {exc}")
    return frames


def _cover_crop_rgba(
    image: Image.Image,
    width: int,
    height: int,
    resample,
    cx_ratio: float = 0.5,
    cy_ratio: float = 0.35,
    zoom: float = 1.0,
) -> Image.Image:
    image_width, image_height = image.size
    scale = max(width / max(1, image_width), height / max(1, image_height)) * zoom
    resized_width = max(width, int(round(image_width * scale)))
    resized_height = max(height, int(round(image_height * scale)))
    resized = image.resize((resized_width, resized_height), resample)
    left = max(
        0,
        min(
            resized_width - width,
            int(round((resized_width - width) * cx_ratio)),
        ),
    )
    top = max(
        0,
        min(
            resized_height - height,
            int(round((resized_height - height) * cy_ratio)),
        ),
    )
    return resized.crop((left, top, left + width, top + height))


def render_character_card(
    raw: bytes | None,
    name: str,
    element: str,
    game_name: str,
    width: int,
    height: int,
    frames: dict[str, bytes],
    resized_frames: dict[tuple[str, int, int], Image.Image] | None = None,
) -> Image.Image:
    Image, ImageDraw, _ = _pillow_modules()
    resample = getattr(Image, "Resampling", Image).LANCZOS
    resized_frames = resized_frames if resized_frames is not None else {}
    color = ELEMENT_COLORS.get(element, (180, 185, 200))
    card = Image.new("RGBA", (width, height), (18, 19, 28, 255))
    if raw:
        with Image.open(BytesIO(raw)) as source:
            portrait = source.convert("RGBA")
        card.alpha_composite(
            _cover_crop_rgba(
                portrait, width, height, resample, cx_ratio=0.5, cy_ratio=0.25
            )
        )
    else:
        draw = ImageDraw.Draw(card)
        letter = (name.replace("[RAID] ", "").strip()[:1] or "?").upper()
        font = load_font(max(32, int(height * 0.22)))
        text_box = draw.textbbox((0, 0), letter, font=font)
        text_x = (width - (text_box[2] - text_box[0])) // 2 - text_box[0]
        text_y = int(height * 0.38) - (text_box[3] - text_box[1]) // 2 - text_box[1]
        draw.text((text_x, text_y), letter, font=font, fill=(*color, 230))

    frame_key = (element, width, height)
    frame = resized_frames.get(frame_key)
    frame_data = frames.get(element)
    if frame_data:
        if frame is None:
            with Image.open(BytesIO(frame_data)) as frame_source:
                frame = frame_source.convert("RGBA").resize((width, height), resample)
            resized_frames[frame_key] = frame
        card.alpha_composite(frame)

    clean_name = name.replace("[RAID] ", "").strip()
    draw = ImageDraw.Draw(card)
    font_size = max(14, int(height * 0.073))
    font = load_font(font_size)
    text_box = draw.textbbox((0, 0), clean_name, font=font, stroke_width=1)
    while text_box[2] - text_box[0] > width * 0.78 and font_size > 14:
        font_size -= 2
        font = load_font(font_size)
        text_box = draw.textbbox((0, 0), clean_name, font=font, stroke_width=1)
    text_x = (width - (text_box[2] - text_box[0])) // 2 - text_box[0]
    text_y = int(height * 0.785) - text_box[1]
    draw.text(
        (text_x, text_y),
        clean_name,
        font=font,
        fill=(*color, 255),
        stroke_width=1,
        stroke_fill=(8, 9, 17, 255),
    )

    game_font_size = max(10, int(height * 0.035))
    game_font = load_font(game_font_size)
    game_box = draw.textbbox((0, 0), game_name, font=game_font, stroke_width=1)
    while game_box[2] - game_box[0] > width * 0.84 and game_font_size > 9:
        game_font_size -= 1
        game_font = load_font(game_font_size)
        game_box = draw.textbbox((0, 0), game_name, font=game_font, stroke_width=1)
    game_x = (width - (game_box[2] - game_box[0])) // 2 - game_box[0]
    game_y = int(height * 0.865) - game_box[1]
    draw.text(
        (game_x, game_y),
        game_name,
        font=game_font,
        fill=(245, 245, 250, 255),
        stroke_width=1,
        stroke_fill=(8, 9, 17, 255),
    )
    accent_y = int(height * 0.94)
    draw.line(
        (int(width * 0.28), accent_y, int(width * 0.72), accent_y),
        fill=(*color, 255),
        width=max(2, int(height * 0.006)),
    )
    border_width = max(3, round(width * 0.01))
    draw.rectangle(
        (0, 0, width - 1, height - 1),
        outline=(*color, 255),
        width=border_width,
    )
    return card


def load_character_card(
    data: bytes | None,
    name: str,
    element: str,
    game_name: str,
    width: int,
    height: int,
    frames: dict[str, bytes],
    resized_frames: dict[tuple[str, int, int], Image.Image] | None = None,
) -> Image.Image:
    if not data:
        return render_character_card(
            None, name, element, game_name, width, height, frames, resized_frames
        )

    Image, _, _ = _pillow_modules()
    try:
        with Image.open(BytesIO(data)) as source:
            card = source.convert("RGBA")
    except (OSError, ValueError) as exc:
        print(f"[Portrait] Failed to decode prebuilt card for {name}: {exc}")
        return render_character_card(
            None, name, element, game_name, width, height, frames, resized_frames
        )

    if card.size != (width, height):
        resample = getattr(Image, "Resampling", Image).LANCZOS
        card = card.resize((width, height), resample)
    return card
