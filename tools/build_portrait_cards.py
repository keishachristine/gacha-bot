from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from portrait_cards import ELEMENT_COLORS, load_element_frames, render_character_card


def resolve_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def find_source(source_dir: Path, character_id: str) -> Path | None:
    for extension in (".png", ".jpg", ".jpeg", ".webp"):
        candidate = source_dir / f"{character_id}{extension}"
        if candidate.is_file():
            return candidate
    return None


def build_cards(source_dir: Path, frame_dir: Path, output_dir: Path) -> tuple[int, int, int]:
    collection_path = ROOT / "games" / "global.json"
    collection = json.loads(collection_path.read_text(encoding="utf-8"))
    characters = collection.get("characters", [])
    if not characters:
        raise ValueError(f"No characters found in {collection_path}.")

    required_elements = {
        character.get("element") or "Neutral"
        for character in characters
        if (character.get("element") or "Neutral") in ELEMENT_COLORS
    }
    frames = load_element_frames(required_elements, frame_dir)
    missing_frames = required_elements - frames.keys()
    if missing_frames:
        missing = ", ".join(sorted(missing_frames))
        raise FileNotFoundError(f"Missing element frame(s) in {frame_dir}: {missing}")

    game_catalog = collection.get("games", {})
    source_paths = {}
    total_source_bytes = 0
    for character in characters:
        character_id = str(character.get("id", "")).strip()
        if not character_id:
            raise ValueError(f"Character is missing an ID: {character!r}")
        source_path = find_source(source_dir, character_id)
        if source_path is None:
            raise FileNotFoundError(
                f"Missing source image for {character_id} in {source_dir}."
            )
        source_paths[character_id] = source_path
        total_source_bytes += source_path.stat().st_size

    output_dir.parent.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    resized_frames = {}
    with tempfile.TemporaryDirectory(
        prefix=".portrait-cards-", dir=output_dir.parent
    ) as temporary_directory:
        staged_dir = Path(temporary_directory)
        for character in characters:
            character_id = str(character["id"]).strip()
            game_id = character.get("game_id") or "honkai_star_rail"
            game_name = game_catalog.get(game_id, {}).get(
                "name", game_id.replace("_", " ").title()
            )
            element = character.get("element") or "Neutral"
            if element not in ELEMENT_COLORS:
                element = "Neutral"

            card = render_character_card(
                source_paths[character_id].read_bytes(),
                character.get("name", "Unknown"),
                element,
                game_name,
                1080,
                1440,
                frames,
                resized_frames,
            )
            card.convert("RGB").save(
                staged_dir / f"{character_id}.webp",
                format="WEBP",
                quality=96,
                method=6,
            )

        total_output_bytes = 0
        for character in characters:
            character_id = str(character["id"]).strip()
            staged_path = staged_dir / f"{character_id}.webp"
            output_path = output_dir / staged_path.name
            total_output_bytes += staged_path.stat().st_size
            os.replace(staged_path, output_path)
            legacy_path = output_dir / f"{character_id}.jpg"
            if legacy_path.is_file():
                legacy_path.unlink()

    return len(characters), total_source_bytes, total_output_bytes


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Pre-render optimized character portrait cards for the bot."
    )
    parser.add_argument(
        "--source-dir",
        default="assets/portrait_sources",
        help="Local directory containing original images named by character ID.",
    )
    parser.add_argument(
        "--frame-dir",
        default="assets/frames",
        help="Directory containing element frame images.",
    )
    parser.add_argument(
        "--output-dir",
        default="assets/portraits",
        help="Directory where optimized character cards are written.",
    )
    args = parser.parse_args()

    count, source_bytes, output_bytes = build_cards(
        resolve_path(args.source_dir),
        resolve_path(args.frame_dir),
        resolve_path(args.output_dir),
    )
    reduction = 100 * (1 - output_bytes / source_bytes) if source_bytes else 0
    print(
        f"Built {count} cards: {source_bytes / 1024 / 1024:.1f} MB sources -> "
        f"{output_bytes / 1024 / 1024:.1f} MB cards ({reduction:.1f}% smaller)."
    )


if __name__ == "__main__":
    main()
