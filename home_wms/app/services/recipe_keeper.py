"""Recipe Keeper Pro (.zip / .rk / .html / .json) parser & Pantry ingredient matcher."""

from __future__ import annotations

import html as html_lib
import io
import json
import posixpath
import re
import sqlite3
import uuid
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MAX_ZIP_UNCOMPRESSED_BYTES = 150 * 1024 * 1024  # 150 MB ZIP bomb cap
MAX_SINGLE_IMAGE_BYTES = 15 * 1024 * 1024       # 15 MB per extracted image

UNICODE_FRACTIONS: dict[str, str] = {
    "¼": "1/4",
    "½": "1/2",
    "¾": "3/4",
    "⅐": "1/7",
    "⅑": "1/9",
    "⅒": "1/10",
    "⅓": "1/3",
    "⅔": "2/3",
    "⅕": "1/5",
    "⅖": "2/5",
    "⅗": "3/5",
    "⅘": "4/5",
    "⅙": "1/6",
    "⅚": "5/6",
    "⅛": "1/8",
    "⅜": "3/8",
    "⅝": "5/8",
    "⅞": "7/8",
}

COOKING_UNITS = {
    "cup", "cups", "c",
    "tbsp", "tbsps", "tbs", "tablespoon", "tablespoons",
    "tsp", "tsps", "teaspoon", "teaspoons",
    "oz", "ounce", "ounces",
    "lb", "lbs", "pound", "pounds",
    "g", "gram", "grams",
    "kg", "kilogram", "kilograms",
    "ml", "milliliter", "milliliters",
    "l", "liter", "liters", "litre", "litres",
    "can", "cans",
    "jar", "jars",
    "bottle", "bottles",
    "box", "boxes",
    "bag", "bags",
    "clove", "cloves",
    "slice", "slices",
    "pkg", "pkgs", "package", "packages", "packet", "packets",
    "container", "containers",
    "each", "ea", "pc", "pcs", "piece", "pieces",
    "pinch", "dash", "bunch", "stalk", "stalks", "sprig", "sprigs",
    "stick", "sticks", "head", "heads",
}

STOP_WORDS = {
    "fresh", "chopped", "diced", "minced", "sliced", "shredded", "grated",
    "crushed", "ground", "whole", "large", "small", "medium", "extra",
    "virgin", "optional", "to", "taste", "for", "serving", "divided",
    "finely", "roughly", "coarsely", "packed", "thawed", "frozen",
    "canned", "drained", "rinsed", "peeled", "seeded", "melted",
    "softened", "room", "temperature", "warm", "cold", "hot", "raw",
    "cooked", "boneless", "skinless", "unsalted", "salted", "sweet",
    "organic", "or", "and", "of", "the", "a", "an", "with", "into",
    "plus", "more", "as", "needed", "about", "approx", "approximately",
    "garnish", "dried", "freshly",
}


def parse_iso_duration(val: str | None) -> str:
    """Convert ISO-8601 duration strings (e.g. PT1H30M) into human text."""
    if not val:
        return ""
    text = str(val).strip()
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", text, flags=re.IGNORECASE)
    if not m or not any(m.groups()):
        return text
    days, hours, mins, secs = (int(g) if g else 0 for g in m.groups())
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if mins:
        parts.append(f"{mins} min" if not parts else f"{mins}m")
    if secs and not parts:
        parts.append(f"{secs}s")
    return " ".join(parts)


def _fraction_to_float(token: str) -> float | None:
    token = token.strip()
    if "/" in token:
        parts = token.split("/", 1)
        try:
            num, den = float(parts[0]), float(parts[1])
            return round(num / den, 4) if den != 0 else None
        except ValueError:
            return None
    try:
        return float(token)
    except ValueError:
        return None


def parse_ingredient_line(raw: str) -> dict[str, Any]:
    """Extract {raw_text, quantity, unit, item_name} from an ingredient line."""
    raw_clean = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not raw_clean:
        return {"raw_text": "", "quantity": None, "unit": None, "item_name": ""}

    normalized = raw_clean
    for uf, ascii_f in UNICODE_FRACTIONS.items():
        if uf in normalized:
            normalized = re.sub(rf"(\d){re.escape(uf)}", rf"\1 {ascii_f}", normalized)
            normalized = normalized.replace(uf, ascii_f)
    normalized = re.sub(r"\s+", " ", normalized).strip()

    qty: float | None = None
    unit: str | None = None
    rest = normalized

    # Match mixed number (1 1/2), fraction (1/2), decimal (1.5), or integer (2), optionally followed by range (-3)
    qty_match = re.match(
        r"^(\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)(?:\s*[-–to]+\s*(?:\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?))?\s+(.*)$",
        normalized,
        flags=re.IGNORECASE,
    )
    if qty_match:
        qty_str = qty_match.group(1).strip()
        rest = qty_match.group(2).strip()
        if " " in qty_str:
            whole, frac = qty_str.split(" ", 1)
            wv = _fraction_to_float(whole)
            fv = _fraction_to_float(frac)
            if wv is not None and fv is not None:
                qty = round(wv + fv, 4)
        else:
            qty = _fraction_to_float(qty_str)

    # Check if next word is a cooking unit
    if rest:
        first_match = re.match(r"^([A-Za-z]+)\.?\s+(.*)$", rest)
        if first_match and first_match.group(1).lower() in COOKING_UNITS:
            unit = first_match.group(1).lower()
            rest = first_match.group(2).strip()

    # Strip leading "of "
    rest = re.sub(r"^of\s+", "", rest, flags=re.IGNORECASE).strip()

    # Build clean item_name (strip parenthetical notes & trailing preparation clauses)
    item_name = re.sub(r"\([^)]*\)", "", rest)
    item_name = item_name.split(",", 1)[0].strip()
    item_name = re.sub(r"\s+", " ", item_name).strip(" -–—.")
    if not item_name:
        item_name = rest or raw_clean

    return {
        "raw_text": raw_clean,
        "quantity": qty,
        "unit": unit,
        "item_name": item_name,
    }


def _clean_text(s: str) -> str:
    s = html_lib.unescape(s or "")
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[ \t\xa0]+", " ", s)
    return s.strip()


def _split_lines(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, list):
        out: list[str] = []
        for item in val:
            if isinstance(item, dict):
                txt = item.get("text") or item.get("name") or item.get("raw_text") or ""
                if item.get("itemListElement") and isinstance(item["itemListElement"], list):
                    out.extend(_split_lines(item["itemListElement"]))
                    continue
                if txt:
                    out.extend(_split_lines(txt))
            else:
                out.extend(_split_lines(str(item)))
        return [x for x in out if x]
    lines = [_clean_text(line) for line in str(val).split("\n")]
    return [line for line in lines if line]


def _normalize_recipe_dict(raw: dict[str, Any], default_source: str = "recipe_keeper") -> dict[str, Any] | None:
    title = _clean_text(str(raw.get("title") or raw.get("name") or ""))
    if not title:
        return None

    raw_ings = raw.get("ingredients") or raw.get("recipeIngredient") or []
    ing_list: list[dict[str, Any]] = []
    if isinstance(raw_ings, list):
        for entry in raw_ings:
            if isinstance(entry, dict):
                rt = _clean_text(str(entry.get("raw_text") or entry.get("text") or entry.get("item_name") or ""))
                if not rt:
                    continue
                parsed = parse_ingredient_line(rt)
                parsed["group_name"] = _clean_text(str(entry.get("group_name") or "")) or None
                ing_list.append(parsed)
            else:
                for line in _split_lines(entry):
                    ing_list.append(parse_ingredient_line(line))
    else:
        for line in _split_lines(raw_ings):
            ing_list.append(parse_ingredient_line(line))

    raw_steps = raw.get("steps") or raw.get("directions") or raw.get("recipeInstructions") or []
    step_list: list[dict[str, Any]] = []
    if isinstance(raw_steps, list):
        for entry in raw_steps:
            if isinstance(entry, dict):
                inst = _clean_text(str(entry.get("instruction") or entry.get("text") or entry.get("name") or ""))
                if entry.get("itemListElement"):
                    for sub in _split_lines(entry["itemListElement"]):
                        step_list.append({"instruction": sub, "group_name": _clean_text(str(entry.get("name") or "")) or None})
                elif inst:
                    step_list.append({"instruction": inst, "group_name": _clean_text(str(entry.get("group_name") or "")) or None})
            else:
                for line in _split_lines(entry):
                    step_list.append({"instruction": line, "group_name": None})
    else:
        for line in _split_lines(raw_steps):
            step_list.append({"instruction": line, "group_name": None})

    rating_val = raw.get("rating")
    rating: float | None = None
    if rating_val is not None and str(rating_val).strip() != "":
        if isinstance(rating_val, dict):
            rating_val = rating_val.get("ratingValue")
        try:
            rating = float(str(rating_val).strip().split()[0])
        except Exception:
            rating = None

    def _join_list_or_str(v: Any) -> str:
        if v is None:
            return ""
        if isinstance(v, list):
            return ", ".join(_clean_text(str(x)) for x in v if str(x).strip())
        return _clean_text(str(v))

    nutr = raw.get("nutrition")
    if isinstance(nutr, dict):
        nutr_str = ", ".join(f"{k}: {v}" for k, v in nutr.items() if k != "@type" and v)
    else:
        nutr_str = _clean_text(str(nutr or ""))

    image_ref = raw.get("image_ref") or raw.get("image") or raw.get("image_filename") or ""
    if isinstance(image_ref, list):
        image_ref = image_ref[0] if image_ref else ""
    if isinstance(image_ref, dict):
        image_ref = image_ref.get("url") or image_ref.get("contentUrl") or ""

    return {
        "title": title,
        "description": _clean_text(str(raw.get("description") or "")) or None,
        "course": _join_list_or_str(raw.get("course") or raw.get("recipeCourse")) or None,
        "category": _join_list_or_str(raw.get("category") or raw.get("recipeCategory")) or None,
        "cuisine": _join_list_or_str(raw.get("cuisine") or raw.get("recipeCuisine")) or None,
        "servings": _join_list_or_str(raw.get("servings") or raw.get("recipeYield")) or None,
        "prep_time": parse_iso_duration(raw.get("prep_time") or raw.get("prepTime")) or None,
        "cook_time": parse_iso_duration(raw.get("cook_time") or raw.get("cookTime")) or None,
        "total_time": parse_iso_duration(raw.get("total_time") or raw.get("totalTime")) or None,
        "rating": rating,
        "source": _clean_text(str(raw.get("source") or raw.get("url") or "")) or None,
        "notes": _clean_text(str(raw.get("notes") or "")) or None,
        "nutrition": nutr_str or None,
        "image_ref": str(image_ref).strip() if image_ref else None,
        "is_favorite": bool(raw.get("is_favorite", False)),
        "import_source": raw.get("import_source") or default_source,
        "external_id": str(raw.get("external_id") or raw.get("uid") or "").strip() or None,
        "ingredients": ing_list,
        "steps": step_list,
    }


class _RecipeKeeperHTMLParser(HTMLParser):
    """Parse Recipe Keeper Pro's recipes.html (Schema.org microdata + class fallbacks + JSON-LD)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.recipes: list[dict[str, Any]] = []
        self.json_ld_blocks: list[str] = []

        self._in_json_ld = False
        self._json_ld_buf: list[str] = []

        self._recipe_depth = 0
        self._current: dict[str, Any] | None = None
        self._prop_stack: list[tuple[str, int, list[str]]] = []
        self._tag_depth = 0
        self._class_section: tuple[str, int, list[str]] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._tag_depth += 1
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        tag_l = tag.lower()

        if tag_l == "script" and "ld+json" in attr_map.get("type", "").lower():
            self._in_json_ld = True
            self._json_ld_buf = []
            return

        itemtype = attr_map.get("itemtype", "").lower()
        classes = set(attr_map.get("class", "").lower().split())

        if self._current is None and ("schema.org/recipe" in itemtype or "recipe-details" in classes):
            self._current = {
                "ingredients": [],
                "steps": [],
                "notes_parts": [],
                "sources": [],
                "categories": [],
                "courses": [],
            }
            self._recipe_depth = self._tag_depth
            return

        if self._current is None:
            return

        # Handle line breaks inside captured text
        if tag_l == "br":
            for _, _, buf in self._prop_stack:
                buf.append("\n")
            if self._class_section:
                self._class_section[2].append("\n")
            return

        # Handle images
        if tag_l == "img":
            src = attr_map.get("src", "").strip()
            itemprop = attr_map.get("itemprop", "").lower()
            if src and (
                "image" in itemprop
                or "recipe-photo" in classes
                or not self._current.get("image_ref")
            ):
                if not src.lower().startswith(("http://", "https://", "data:")):
                    self._current["image_ref"] = src
                elif not self._current.get("image_ref"):
                    self._current["image_ref"] = src

        # Handle <meta itemprop="..." content="...">
        itemprop = attr_map.get("itemprop", "").strip()
        if tag_l == "meta" and itemprop:
            content = attr_map.get("content", "").strip()
            if content:
                self._store_prop(itemprop, content, attr_map)
            return

        # Handle <a itemprop="recipeSource"|"url" href="...">
        if tag_l == "a" and itemprop in ("recipeSource", "url", "recipesource"):
            href = attr_map.get("href", "").strip()
            if href:
                self._current["sources"].append(href)

        if itemprop:
            # Push capturing buffer for this itemprop
            self._prop_stack.append((itemprop, self._tag_depth, []))
        elif not self._prop_stack:
            # Class-based fallbacks used by some Recipe Keeper exports
            if "recipe-ingredients" in classes:
                self._class_section = ("ingredients", self._tag_depth, [])
            elif "recipe-directions" in classes:
                self._class_section = ("steps", self._tag_depth, [])
            elif "recipe-notes" in classes:
                self._class_section = ("notes", self._tag_depth, [])
            elif "recipe-source" in classes:
                self._class_section = ("source", self._tag_depth, [])
            elif "recipe-name" in classes or "recipe-title" in classes:
                self._class_section = ("title", self._tag_depth, [])

        # Capture paragraph/list breaks in directions or notes
        if tag_l in ("p", "li", "div"):
            for _, _, buf in self._prop_stack:
                if buf and buf[-1] != "\n":
                    buf.append("\n")
            if self._class_section and self._class_section[2] and self._class_section[2][-1] != "\n":
                self._class_section[2].append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._in_json_ld:
            self._json_ld_buf.append(data)
            return
        if self._current is None:
            return
        if self._prop_stack:
            self._prop_stack[-1][2].append(data)
        elif self._class_section:
            self._class_section[2].append(data)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if self._in_json_ld and tag_l == "script":
            self._in_json_ld = False
            raw = "".join(self._json_ld_buf).strip()
            if raw:
                self.json_ld_blocks.append(raw)
            self._tag_depth -= 1
            return

        if self._current is not None:
            # Close matching itemprop entries at this depth
            while self._prop_stack and self._prop_stack[-1][1] == self._tag_depth:
                prop_name, _, buf = self._prop_stack.pop()
                text = _clean_text("".join(buf))
                if text:
                    self._store_prop(prop_name, text, {})

            if self._class_section and self._class_section[1] == self._tag_depth:
                sec, _, buf = self._class_section
                self._class_section = None
                text = _clean_text("".join(buf))
                if text:
                    if sec == "title" and not self._current.get("name"):
                        self._current["name"] = text
                    elif sec == "ingredients" and not self._current["ingredients"]:
                        self._current["ingredients"].extend(_split_lines(text))
                    elif sec == "steps" and not self._current["steps"]:
                        self._current["steps"].extend(_split_lines(text))
                    elif sec == "notes" and not self._current["notes_parts"]:
                        self._current["notes_parts"].append(text)
                    elif sec == "source" and not self._current["sources"]:
                        self._current["sources"].append(text)

            if self._tag_depth == self._recipe_depth:
                self._finalize_current()

        self._tag_depth = max(0, self._tag_depth - 1)

    def _store_prop(self, prop: str, text: str, attrs: dict[str, str]) -> None:
        assert self._current is not None
        p = prop.lower()
        dt = attrs.get("datetime", "").strip()
        if p == "name" and not self._current.get("name"):
            self._current["name"] = text
        elif p == "description":
            self._current["description"] = text
        elif p in ("recipecourse", "course"):
            self._current["courses"].append(text)
        elif p in ("recipecategory", "category"):
            self._current["categories"].append(text)
        elif p in ("recipecuisine", "cuisine"):
            self._current["cuisine"] = text
        elif p in ("recipeyield", "yield", "servings"):
            self._current["servings"] = text
        elif p == "preptime":
            self._current["prepTime"] = dt or text
        elif p == "cooktime":
            self._current["cookTime"] = dt or text
        elif p == "totaltime":
            self._current["totalTime"] = dt or text
        elif p in ("reciperating", "ratingvalue", "rating"):
            self._current["rating"] = attrs.get("content", text)
        elif p in ("recipeingredient", "ingredients"):
            self._current["ingredients"].extend(_split_lines(text))
        elif p in ("recipedirections", "recipeinstructions"):
            self._current["steps"].extend(_split_lines(text))
        elif p in ("recipenotes", "notes", "comment"):
            self._current["notes_parts"].append(text)
        elif p in ("recipesource", "source", "url"):
            self._current["sources"].append(text)
        elif p == "nutrition":
            self._current["nutrition"] = text
        elif p == "image" and not self._current.get("image_ref"):
            self._current["image_ref"] = text

    def _finalize_current(self) -> None:
        assert self._current is not None
        cur = self._current
        self._current = None
        cur["notes"] = "\n".join(dict.fromkeys(cur.pop("notes_parts", [])))
        cur["source"] = ", ".join(dict.fromkeys(cur.pop("sources", [])))
        cur["category"] = ", ".join(dict.fromkeys(cur.pop("categories", [])))
        cur["course"] = ", ".join(dict.fromkeys(cur.pop("courses", [])))
        # Deduplicate exact duplicate lines caused by nested markup
        cur["ingredients"] = list(dict.fromkeys(x for x in cur["ingredients"] if x))
        cur["steps"] = list(dict.fromkeys(x for x in cur["steps"] if x))
        norm = _normalize_recipe_dict(cur, default_source="recipe_keeper")
        if norm:
            self.recipes.append(norm)


def _extract_json_ld_recipes(raw_json: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        data = json.loads(raw_json)
    except Exception:
        return out

    def visit(node: Any) -> None:
        if isinstance(node, list):
            for el in node:
                visit(el)
        elif isinstance(node, dict):
            node_type = node.get("@type", "")
            types = node_type if isinstance(node_type, list) else [node_type]
            if any(str(t).lower() == "recipe" for t in types):
                norm = _normalize_recipe_dict(node, default_source="json_ld")
                if norm:
                    out.append(norm)
            elif "@graph" in node:
                visit(node["@graph"])

    visit(data)
    return out


def _save_zip_image(zf: zipfile.ZipFile, img_ref: str, images_dir: Path) -> str | None:
    if not img_ref or img_ref.lower().startswith(("http://", "https://", "data:")):
        return None
    norm_ref = posixpath.normpath(img_ref.replace("\\", "/").lstrip("./"))
    if ".." in norm_ref.split("/"):
        return None

    # Build lookup by exact normalized path and by lowercase basename
    members = zf.namelist()
    target = None
    for m in members:
        nm = posixpath.normpath(m.replace("\\", "/").lstrip("./"))
        if nm.lower() == norm_ref.lower():
            target = m
            break
    if target is None:
        ref_base = posixpath.basename(norm_ref).lower()
        for m in members:
            if posixpath.basename(m).lower() == ref_base:
                target = m
                break
    if target is None:
        return None

    ext = Path(target).suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        return None

    info = zf.getinfo(target)
    if info.file_size > MAX_SINGLE_IMAGE_BYTES:
        return None

    data = zf.read(target)
    if not data or len(data) > MAX_SINGLE_IMAGE_BYTES:
        return None

    # Validate image header before persisting to disk
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as test_img:
            test_img.verify()
    except Exception:
        return None

    images_dir.mkdir(parents=True, exist_ok=True)
    out_name = f"{uuid.uuid4().hex}{ext}"
    (images_dir / out_name).write_bytes(data)
    return out_name


def parse_recipe_keeper_upload(filename: str, content: bytes, images_dir: Path) -> tuple[list[dict[str, Any]], int]:
    """Parse an uploaded Recipe Keeper Pro .zip/.rk, .html, or .json file.

    Returns (parsed_recipes, images_saved_count).
    """
    ext = Path(filename or "").suffix.lower()
    recipes: list[dict[str, Any]] = []
    images_saved = 0

    if ext in (".zip", ".rk"):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                total_uncompressed = sum(info.file_size for info in zf.infolist())
                if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
                    raise ValueError("ZIP archive expands beyond the 150 MB safety limit.")
                html_files = [n for n in zf.namelist() if n.lower().endswith((".html", ".htm"))]
                json_files = [n for n in zf.namelist() if n.lower().endswith(".json")]
                if html_files:
                    # Prefer recipes.html if present
                    html_files.sort(key=lambda n: (0 if "recipes.html" in n.lower() else 1, n))
                    for hf in html_files:
                        text = zf.read(hf).decode("utf-8", errors="replace")
                        parser = _RecipeKeeperHTMLParser()
                        parser.feed(text)
                        if parser._current is not None:
                            parser._finalize_current()
                        for rec in parser.recipes:
                            if rec.get("image_ref"):
                                saved = _save_zip_image(zf, rec["image_ref"], images_dir)
                                if saved:
                                    rec["image_filename"] = saved
                                    images_saved += 1
                            recipes.append(rec)
                        for block in parser.json_ld_blocks:
                            for rec in _extract_json_ld_recipes(block):
                                if rec.get("image_ref"):
                                    saved = _save_zip_image(zf, rec["image_ref"], images_dir)
                                    if saved:
                                        rec["image_filename"] = saved
                                        images_saved += 1
                                recipes.append(rec)
                elif json_files:
                    for jf in json_files:
                        text = zf.read(jf).decode("utf-8", errors="replace")
                        recs = _parse_json_recipes(text)
                        for rec in recs:
                            if rec.get("image_ref"):
                                saved = _save_zip_image(zf, rec["image_ref"], images_dir)
                                if saved:
                                    rec["image_filename"] = saved
                                    images_saved += 1
                            recipes.append(rec)
                else:
                    raise ValueError("ZIP archive does not contain a recipes.html or .json file.")
        except zipfile.BadZipFile as exc:
            raise ValueError(f"Could not read archive '{filename}': {exc}") from exc
    elif ext in (".html", ".htm"):
        text = content.decode("utf-8", errors="replace")
        parser = _RecipeKeeperHTMLParser()
        parser.feed(text)
        if parser._current is not None:
            parser._finalize_current()
        recipes.extend(parser.recipes)
        for block in parser.json_ld_blocks:
            recipes.extend(_extract_json_ld_recipes(block))
    elif ext == ".json":
        text = content.decode("utf-8", errors="replace")
        recipes.extend(_parse_json_recipes(text))
    else:
        raise ValueError("Unsupported file type. Upload a Recipe Keeper .zip, .rk, .html, or .json export.")

    return recipes, images_saved


def _parse_json_recipes(text: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(text)
    except Exception as exc:
        raise ValueError(f"Invalid JSON file: {exc}") from exc

    raw_list: list[Any] = []
    if isinstance(data, list):
        raw_list = data
    elif isinstance(data, dict):
        if isinstance(data.get("recipes"), list):
            raw_list = data["recipes"]
        elif isinstance(data.get("@graph"), list):
            raw_list = data["@graph"]
        else:
            raw_list = [data]

    out: list[dict[str, Any]] = []
    for item in raw_list:
        if isinstance(item, dict):
            norm = _normalize_recipe_dict(item, default_source="json_import")
            if norm:
                out.append(norm)
    return out


def _normalize_match_tokens(text: str) -> set[str]:
    clean = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    tokens: set[str] = set()
    for tok in clean.split():
        if len(tok) <= 1 or tok in STOP_WORDS:
            continue
        if tok.endswith("es") and len(tok) > 4:
            tok = tok[:-2]
        elif tok.endswith("s") and len(tok) > 3:
            tok = tok[:-1]
        tokens.add(tok)
    return tokens


def load_active_pantry_summary(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT i.id, i.name, i.package_size, i.unit,
               COALESCE(SUM(CASE WHEN sl.status != 'consumed' THEN sl.quantity ELSE 0 END), 0) AS total_qty
        FROM items i
        LEFT JOIN stock_lots sl ON sl.item_id = i.id
        GROUP BY i.id
        HAVING total_qty > 0
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["_name_l"] = d["name"].lower().strip()
        d["_tokens"] = _normalize_match_tokens(d["name"])
        out.append(d)
    return out


def match_recipe_ingredients_to_pantry(
    conn: sqlite3.Connection,
    ingredients: list[dict[str, Any]],
    pantry_items: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], int, int]:
    """Annotate each recipe ingredient with Pantry match metadata."""
    pantry = pantry_items if pantry_items is not None else load_active_pantry_summary(conn)
    by_id = {int(p["id"]): p for p in pantry}

    enriched: list[dict[str, Any]] = []
    in_pantry_count = 0

    for ing in ingredients:
        d = dict(ing)
        matched = None

        linked_id = d.get("linked_item_id")
        if linked_id is not None and int(linked_id) in by_id:
            matched = by_id[int(linked_id)]
        else:
            cand_name = (d.get("item_name") or d.get("raw_text") or "").strip().lower()
            cand_tokens = _normalize_match_tokens(cand_name)

            # 1. Exact or substring match
            best_score = 0.0
            for p in pantry:
                pname = p["_name_l"]
                if not pname or not cand_name:
                    continue
                if pname == cand_name:
                    matched = p
                    break
                if len(pname) >= 3 and (
                    re.search(rf"\b{re.escape(pname)}\b", cand_name)
                    or (len(cand_name) >= 3 and re.search(rf"\b{re.escape(cand_name)}\b", pname))
                ):
                    score = 0.85
                    if score > best_score:
                        best_score = score
                        matched = p
                elif cand_tokens and p["_tokens"]:
                    overlap = len(cand_tokens & p["_tokens"])
                    if overlap > 0:
                        score = overlap / min(len(cand_tokens), len(p["_tokens"]))
                        if score >= 0.75 and score > best_score:
                            best_score = score
                            matched = p

        if matched:
            in_pantry_count += 1
            d["in_pantry"] = True
            d["matched_item_id"] = int(matched["id"])
            d["matched_item_name"] = matched["name"]
            d["matched_qty"] = round(float(matched["total_qty"]), 2)
            d["matched_unit"] = matched["unit"]
            d["matched_size"] = matched["package_size"]
        else:
            d["in_pantry"] = False
            d["matched_item_id"] = None
            d["matched_item_name"] = None
            d["matched_qty"] = 0
            d["matched_unit"] = None
            d["matched_size"] = None

        enriched.append(d)

    return enriched, in_pantry_count, len(enriched)
