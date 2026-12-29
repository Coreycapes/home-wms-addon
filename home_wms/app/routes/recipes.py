"""Recipe Books, Recipes CRUD, Recipe Keeper Pro import, and Pantry matching routes."""

from __future__ import annotations

import secrets
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.config import get_recipe_images_dir, load_settings
from app.database import db_session, utc_now_iso
from app.services.ha_client import HomeAssistantClient
from app.services.recipe_keeper import (
    load_active_pantry_summary,
    match_recipe_ingredients_to_pantry,
    parse_ingredient_line,
    parse_recipe_keeper_upload,
)
from app.services.restock import format_grocery_label

router = APIRouter(prefix="/api/recipes", tags=["recipes"])


class BookCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: Optional[str] = None
    owner_name: str = "Me"


class RecipeCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    book_id: Optional[int] = None
    description: Optional[str] = None
    course: Optional[str] = None
    category: Optional[str] = None
    cuisine: Optional[str] = None
    servings: Optional[str] = None
    prep_time: Optional[str] = None
    cook_time: Optional[str] = None
    total_time: Optional[str] = None
    rating: Optional[float] = None
    source: Optional[str] = None
    notes: Optional[str] = None
    is_favorite: bool = False
    ingredients: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)


class RecipeUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    book_id: Optional[int] = None
    description: Optional[str] = None
    course: Optional[str] = None
    category: Optional[str] = None
    cuisine: Optional[str] = None
    servings: Optional[str] = None
    prep_time: Optional[str] = None
    cook_time: Optional[str] = None
    total_time: Optional[str] = None
    rating: Optional[float] = None
    source: Optional[str] = None
    notes: Optional[str] = None
    is_favorite: Optional[bool] = None
    ingredients: Optional[list[str]] = None
    steps: Optional[list[str]] = None


class MissingToGroceryRequest(BaseModel):
    ingredients: Optional[list[str]] = None
    sync_now: bool = True


def _ensure_default_book_id(conn) -> int:
    row = conn.execute("SELECT id FROM recipe_books ORDER BY id ASC LIMIT 1").fetchone()
    if row:
        return int(row["id"])
    now = utc_now_iso()
    cur = conn.execute(
        """
        INSERT INTO recipe_books (uid, name, description, owner_name, visibility, share_token, created_at, updated_at)
        VALUES (?, 'My Recipes', 'Personal recipe book & Recipe Keeper Pro imports', 'Me', 'private', ?, ?, ?)
        """,
        (uuid.uuid4().hex, secrets.token_urlsafe(18), now, now),
    )
    return int(cur.lastrowid)


def _load_full_recipe(conn, row, pantry=None) -> dict:
    rec = dict(row)
    rec["is_favorite"] = bool(rec["is_favorite"])
    book_row = conn.execute("SELECT name, owner_name FROM recipe_books WHERE id = ?", (rec["book_id"],)).fetchone()
    rec["book_name"] = book_row["name"] if book_row else ""
    rec["image_url"] = f"api/recipes/images/{rec['image_filename']}" if rec.get("image_filename") else None

    ing_rows = conn.execute(
        "SELECT * FROM recipe_ingredients WHERE recipe_id = ? ORDER BY position ASC, id ASC",
        (rec["id"],),
    ).fetchall()
    ingredients, in_pantry, total_ing = match_recipe_ingredients_to_pantry(
        conn, [dict(ir) for ir in ing_rows], pantry_items=pantry
    )
    step_rows = conn.execute(
        "SELECT * FROM recipe_steps WHERE recipe_id = ? ORDER BY position ASC, id ASC",
        (rec["id"],),
    ).fetchall()

    rec["ingredients"] = ingredients
    rec["steps"] = [dict(sr) for sr in step_rows]
    rec["in_pantry_count"] = in_pantry
    rec["total_ingredients"] = total_ing
    rec["match_pct"] = int(round((in_pantry / total_ing) * 100)) if total_ing > 0 else 0
    return rec


def _save_ingredients_and_steps(conn, recipe_id: int, ingredients: list[dict], steps: list[dict]) -> None:
    conn.execute("DELETE FROM recipe_ingredients WHERE recipe_id = ?", (recipe_id,))
    conn.execute("DELETE FROM recipe_steps WHERE recipe_id = ?", (recipe_id,))
    for idx, ing in enumerate(ingredients):
        raw_text = (ing.get("raw_text") or "").strip()
        if not raw_text:
            continue
        conn.execute(
            """
            INSERT INTO recipe_ingredients (recipe_id, position, raw_text, quantity, unit, item_name, group_name, linked_item_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                recipe_id,
                idx,
                raw_text,
                ing.get("quantity"),
                ing.get("unit"),
                ing.get("item_name"),
                ing.get("group_name"),
                ing.get("linked_item_id"),
            ),
        )
    for idx, st in enumerate(steps):
        inst = (st.get("instruction") or "").strip()
        if not inst:
            continue
        conn.execute(
            """
            INSERT INTO recipe_steps (recipe_id, position, instruction, group_name)
            VALUES (?, ?, ?, ?)
            """,
            (recipe_id, idx, inst, st.get("group_name")),
        )


@router.get("/books")
def list_books() -> dict:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT rb.*, COUNT(r.id) AS recipe_count
            FROM recipe_books rb
            LEFT JOIN recipes r ON r.book_id = rb.id
            GROUP BY rb.id
            ORDER BY rb.id ASC
            """
        ).fetchall()
    return {"books": [dict(r) for r in rows]}


@router.post("/books", status_code=201)
def create_book(payload: BookCreate) -> dict:
    now = utc_now_iso()
    with db_session() as conn:
        cur = conn.execute(
            """
            INSERT INTO recipe_books (uid, name, description, owner_name, visibility, share_token, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'private', ?, ?, ?)
            """,
            (
                uuid.uuid4().hex,
                payload.name.strip(),
                (payload.description or "").strip() or None,
                (payload.owner_name or "Me").strip() or "Me",
                secrets.token_urlsafe(18),
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM recipe_books WHERE id = ?", (cur.lastrowid,)).fetchone()
        data = dict(row)
        data["recipe_count"] = 0
        return data


def _load_recipes_bulk(conn, rows, pantry=None) -> list[dict]:
    """Load multiple recipes with books, ingredients, and steps in 3 bulk queries (no N+1)."""
    if not rows:
        return []
    pantry_list = pantry if pantry is not None else load_active_pantry_summary(conn)
    book_rows = conn.execute("SELECT id, name FROM recipe_books").fetchall()
    book_map = {int(b["id"]): b["name"] for b in book_rows}

    recipe_ids = [int(r["id"]) for r in rows]
    placeholders = ",".join("?" for _ in recipe_ids)
    ing_by_rec: dict[int, list[dict]] = {rid: [] for rid in recipe_ids}
    for ir in conn.execute(
        f"SELECT * FROM recipe_ingredients WHERE recipe_id IN ({placeholders}) ORDER BY recipe_id ASC, position ASC, id ASC",
        recipe_ids,
    ).fetchall():
        ing_by_rec[int(ir["recipe_id"])].append(dict(ir))

    steps_by_rec: dict[int, list[dict]] = {rid: [] for rid in recipe_ids}
    for sr in conn.execute(
        f"SELECT * FROM recipe_steps WHERE recipe_id IN ({placeholders}) ORDER BY recipe_id ASC, position ASC, id ASC",
        recipe_ids,
    ).fetchall():
        steps_by_rec[int(sr["recipe_id"])].append(dict(sr))

    out: list[dict] = []
    for row in rows:
        rec = dict(row)
        rid = int(rec["id"])
        rec["is_favorite"] = bool(rec["is_favorite"])
        rec["book_name"] = book_map.get(int(rec["book_id"]), "")
        rec["image_url"] = f"api/recipes/images/{rec['image_filename']}" if rec.get("image_filename") else None
        ingredients, in_pantry, total_ing = match_recipe_ingredients_to_pantry(
            conn, ing_by_rec.get(rid, []), pantry_items=pantry_list
        )
        rec["ingredients"] = ingredients
        rec["steps"] = steps_by_rec.get(rid, [])
        rec["in_pantry_count"] = in_pantry
        rec["total_ingredients"] = total_ing
        rec["match_pct"] = int(round((in_pantry / total_ing) * 100)) if total_ing > 0 else 0
        out.append(rec)
    return out


@router.delete("/books/{book_id}")
def delete_book(book_id: int) -> dict:
    with db_session() as conn:
        total = conn.execute("SELECT COUNT(*) FROM recipe_books").fetchone()[0]
        if total <= 1:
            raise HTTPException(status_code=400, detail="Cannot delete the last remaining recipe book.")
        existing = conn.execute("SELECT id FROM recipe_books WHERE id = ?", (book_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Recipe book not found.")
        img_rows = conn.execute(
            "SELECT DISTINCT image_filename FROM recipes WHERE book_id = ? AND image_filename IS NOT NULL",
            (book_id,),
        ).fetchall()
        img_names = [r["image_filename"] for r in img_rows if r["image_filename"]]
        conn.execute("DELETE FROM recipe_books WHERE id = ?", (book_id,))
        for img_name in img_names:
            still_used = conn.execute(
                "SELECT 1 FROM recipes WHERE image_filename = ? LIMIT 1", (img_name,)
            ).fetchone()
            if not still_used:
                img_path = get_recipe_images_dir() / Path(img_name).name
                if img_path.is_file():
                    try:
                        img_path.unlink()
                    except Exception:
                        pass
        return {"deleted": True, "id": book_id}


@router.get("/books/{book_id}/export")
def export_book(book_id: int) -> dict:
    with db_session() as conn:
        book = conn.execute("SELECT id, uid, name, description, owner_name, visibility, created_at, updated_at FROM recipe_books WHERE id = ?", (book_id,)).fetchone()
        if not book:
            raise HTTPException(status_code=404, detail="Recipe book not found.")
        rows = conn.execute("SELECT * FROM recipes WHERE book_id = ? ORDER BY title ASC", (book_id,)).fetchall()
        exported_recipes = []
        for r in rows:
            ings = conn.execute(
                "SELECT raw_text, quantity, unit, item_name, group_name FROM recipe_ingredients WHERE recipe_id = ? ORDER BY position ASC",
                (r["id"],),
            ).fetchall()
            steps = conn.execute(
                "SELECT instruction, group_name FROM recipe_steps WHERE recipe_id = ? ORDER BY position ASC",
                (r["id"],),
            ).fetchall()
            exported_recipes.append(
                {
                    "uid": r["uid"],
                    "title": r["title"],
                    "description": r["description"],
                    "course": r["course"],
                    "category": r["category"],
                    "cuisine": r["cuisine"],
                    "servings": r["servings"],
                    "prep_time": r["prep_time"],
                    "cook_time": r["cook_time"],
                    "total_time": r["total_time"],
                    "rating": r["rating"],
                    "source": r["source"],
                    "notes": r["notes"],
                    "nutrition": r["nutrition"],
                    "is_favorite": bool(r["is_favorite"]),
                    "ingredients": [dict(i) for i in ings],
                    "steps": [dict(s) for s in steps],
                }
            )
    return {
        "format": "home_wms_recipe_book",
        "version": 1,
        "book": dict(book),
        "recipes": exported_recipes,
    }


@router.get("/images/{filename}")
def get_recipe_image(filename: str) -> FileResponse:
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid image filename.")
    safe_name = Path(filename).name
    path = get_recipe_images_dir() / safe_name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Recipe image not found.")
    return FileResponse(str(path))


@router.get("")
def list_recipes(
    q: Optional[str] = Query(default=None),
    book_id: Optional[int] = Query(default=None),
    category: Optional[str] = Query(default=None),
    favorite: Optional[bool] = Query(default=None),
    cookable: Optional[bool] = Query(default=None),
) -> dict:
    with db_session() as conn:
        pantry = load_active_pantry_summary(conn)
        sql = "SELECT * FROM recipes"
        params: list = []
        clauses: list[str] = []
        if book_id is not None:
            clauses.append("book_id = ?")
            params.append(book_id)
        if favorite:
            clauses.append("is_favorite = 1")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY is_favorite DESC, updated_at DESC, title ASC"

        rows = conn.execute(sql, params).fetchall()
        loaded = _load_recipes_bulk(conn, rows, pantry=pantry)
        results: list[dict] = []
        ql = q.strip().lower() if q else ""
        cl = category.strip().lower() if category else ""

        for full in loaded:
            if cl and cl not in (full.get("category") or "").lower() and cl not in (full.get("course") or "").lower():
                continue
            if ql:
                haystack = " ".join(
                    [
                        full.get("title") or "",
                        full.get("course") or "",
                        full.get("category") or "",
                        full.get("cuisine") or "",
                        full.get("notes") or "",
                        " ".join(i.get("raw_text") or "" for i in full["ingredients"]),
                    ]
                ).lower()
                if ql not in haystack:
                    continue
            if cookable and (full["total_ingredients"] == 0 or full["match_pct"] < 80):
                continue
            results.append(full)

    return {"recipes": results, "count": len(results)}


@router.post("", status_code=201)
def create_recipe(payload: RecipeCreate) -> dict:
    now = utc_now_iso()
    with db_session() as conn:
        book_id = payload.book_id or _ensure_default_book_id(conn)
        if not conn.execute("SELECT id FROM recipe_books WHERE id = ?", (book_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Recipe book not found.")
        cur = conn.execute(
            """
            INSERT INTO recipes (
                uid, book_id, title, description, course, category, cuisine, servings,
                prep_time, cook_time, total_time, rating, source, notes,
                import_source, is_favorite, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'manual', ?, ?, ?)
            """,
            (
                uuid.uuid4().hex,
                book_id,
                payload.title.strip(),
                (payload.description or "").strip() or None,
                (payload.course or "").strip() or None,
                (payload.category or "").strip() or None,
                (payload.cuisine or "").strip() or None,
                (payload.servings or "").strip() or None,
                (payload.prep_time or "").strip() or None,
                (payload.cook_time or "").strip() or None,
                (payload.total_time or "").strip() or None,
                payload.rating,
                (payload.source or "").strip() or None,
                (payload.notes or "").strip() or None,
                1 if payload.is_favorite else 0,
                now,
                now,
            ),
        )
        recipe_id = int(cur.lastrowid)
        ings = [parse_ingredient_line(line) for line in payload.ingredients if line and line.strip()]
        steps = [{"instruction": line.strip(), "group_name": None} for line in payload.steps if line and line.strip()]
        _save_ingredients_and_steps(conn, recipe_id, ings, steps)
        conn.execute("UPDATE recipe_books SET updated_at = ? WHERE id = ?", (now, book_id))
        row = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        return _load_full_recipe(conn, row)


MAX_RECIPE_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB


@router.post("/import/recipe-keeper", status_code=201)
async def import_recipe_keeper(
    file: UploadFile = File(...),
    book_id: Optional[int] = Form(default=None),
    new_book_name: Optional[str] = Form(default=None),
) -> dict:
    content = await file.read(MAX_RECIPE_UPLOAD_BYTES + 1)
    if len(content) > MAX_RECIPE_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Uploaded archive is too large (max 50 MB).")
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    try:
        parsed_recipes, images_saved = parse_recipe_keeper_upload(
            file.filename or "recipes.zip", content, get_recipe_images_dir()
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not parsed_recipes:
        raise HTTPException(status_code=400, detail="No recipes could be found in that file.")

    now = utc_now_iso()
    imported = 0
    updated = 0
    touched_ids: list[int] = []

    with db_session() as conn:
        if new_book_name and new_book_name.strip():
            cur = conn.execute(
                """
                INSERT INTO recipe_books (uid, name, description, owner_name, visibility, share_token, created_at, updated_at)
                VALUES (?, ?, 'Imported from Recipe Keeper Pro', 'Me', 'private', ?, ?, ?)
                """,
                (uuid.uuid4().hex, new_book_name.strip(), secrets.token_urlsafe(18), now, now),
            )
            target_book_id = int(cur.lastrowid)
        elif book_id is not None:
            if not conn.execute("SELECT id FROM recipe_books WHERE id = ?", (book_id,)).fetchone():
                raise HTTPException(status_code=404, detail="Recipe book not found.")
            target_book_id = book_id
        else:
            target_book_id = _ensure_default_book_id(conn)

        book_name = conn.execute("SELECT name FROM recipe_books WHERE id = ?", (target_book_id,)).fetchone()["name"]

        for rec in parsed_recipes:
            existing = conn.execute(
                "SELECT id, image_filename FROM recipes WHERE book_id = ? AND LOWER(title) = LOWER(?) LIMIT 1",
                (target_book_id, rec["title"]),
            ).fetchone()
            if existing:
                recipe_id = int(existing["id"])
                img_file = rec.get("image_filename") or existing["image_filename"]
                conn.execute(
                    """
                    UPDATE recipes
                    SET description = ?, course = ?, category = ?, cuisine = ?, servings = ?,
                        prep_time = ?, cook_time = ?, total_time = ?, rating = ?, source = ?,
                        notes = ?, nutrition = ?, image_filename = ?, import_source = ?,
                        external_id = COALESCE(?, external_id), updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        rec.get("description"),
                        rec.get("course"),
                        rec.get("category"),
                        rec.get("cuisine"),
                        rec.get("servings"),
                        rec.get("prep_time"),
                        rec.get("cook_time"),
                        rec.get("total_time"),
                        rec.get("rating"),
                        rec.get("source"),
                        rec.get("notes"),
                        rec.get("nutrition"),
                        img_file,
                        rec.get("import_source", "recipe_keeper"),
                        rec.get("external_id"),
                        now,
                        recipe_id,
                    ),
                )
                updated += 1
            else:
                cur = conn.execute(
                    """
                    INSERT INTO recipes (
                        uid, book_id, title, description, course, category, cuisine, servings,
                        prep_time, cook_time, total_time, rating, source, notes, nutrition,
                        image_filename, import_source, external_id, is_favorite, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        uuid.uuid4().hex,
                        target_book_id,
                        rec["title"],
                        rec.get("description"),
                        rec.get("course"),
                        rec.get("category"),
                        rec.get("cuisine"),
                        rec.get("servings"),
                        rec.get("prep_time"),
                        rec.get("cook_time"),
                        rec.get("total_time"),
                        rec.get("rating"),
                        rec.get("source"),
                        rec.get("notes"),
                        rec.get("nutrition"),
                        rec.get("image_filename"),
                        rec.get("import_source", "recipe_keeper"),
                        rec.get("external_id"),
                        1 if rec.get("is_favorite") else 0,
                        now,
                        now,
                    ),
                )
                recipe_id = int(cur.lastrowid)
                imported += 1

            _save_ingredients_and_steps(conn, recipe_id, rec.get("ingredients", []), rec.get("steps", []))
            touched_ids.append(recipe_id)

        conn.execute("UPDATE recipe_books SET updated_at = ? WHERE id = ?", (now, target_book_id))
        pantry = load_active_pantry_summary(conn)
        loaded_recipes = [
            _load_full_recipe(conn, conn.execute("SELECT * FROM recipes WHERE id = ?", (rid,)).fetchone(), pantry=pantry)
            for rid in touched_ids
        ]

    return {
        "book_id": target_book_id,
        "book_name": book_name,
        "imported": imported,
        "updated": updated,
        "total_parsed": len(parsed_recipes),
        "images_saved": images_saved,
        "recipes": loaded_recipes,
    }


@router.get("/{recipe_id}")
def get_recipe(recipe_id: int) -> dict:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Recipe not found.")
        return _load_full_recipe(conn, row)


@router.patch("/{recipe_id}")
def update_recipe(recipe_id: int, payload: RecipeUpdate) -> dict:
    with db_session() as conn:
        existing = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Recipe not found.")
        data = payload.model_dump(exclude_unset=True)
        new_ings = data.pop("ingredients", None)
        new_steps = data.pop("steps", None)
        if "is_favorite" in data and data["is_favorite"] is not None:
            data["is_favorite"] = 1 if data["is_favorite"] else 0
        if "book_id" in data and data["book_id"] is not None:
            if not conn.execute("SELECT id FROM recipe_books WHERE id = ?", (data["book_id"],)).fetchone():
                raise HTTPException(status_code=404, detail="Target recipe book not found.")
        data["updated_at"] = utc_now_iso()
        if data:
            assignments = ", ".join(f"{k} = ?" for k in data.keys())
            conn.execute(f"UPDATE recipes SET {assignments} WHERE id = ?", list(data.values()) + [recipe_id])
        if new_ings is not None or new_steps is not None:
            ings_parsed = (
                [parse_ingredient_line(line) for line in new_ings if line and line.strip()]
                if new_ings is not None
                else [dict(r) for r in conn.execute("SELECT * FROM recipe_ingredients WHERE recipe_id = ? ORDER BY position ASC", (recipe_id,)).fetchall()]
            )
            steps_parsed = (
                [{"instruction": line.strip(), "group_name": None} for line in new_steps if line and line.strip()]
                if new_steps is not None
                else [dict(r) for r in conn.execute("SELECT * FROM recipe_steps WHERE recipe_id = ? ORDER BY position ASC", (recipe_id,)).fetchall()]
            )
            _save_ingredients_and_steps(conn, recipe_id, ings_parsed, steps_parsed)

        row = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        return _load_full_recipe(conn, row)


@router.delete("/{recipe_id}")
def delete_recipe(recipe_id: int) -> dict:
    with db_session() as conn:
        existing = conn.execute("SELECT id, image_filename FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Recipe not found.")
        img_name = existing["image_filename"]
        conn.execute("DELETE FROM recipes WHERE id = ?", (recipe_id,))
        if img_name:
            other = conn.execute("SELECT 1 FROM recipes WHERE image_filename = ? LIMIT 1", (img_name,)).fetchone()
            if not other:
                img_path = get_recipe_images_dir() / Path(img_name).name
                if img_path.is_file():
                    try:
                        img_path.unlink()
                    except Exception:
                        pass
        return {"deleted": True, "id": recipe_id}


@router.post("/{recipe_id}/missing-to-grocery")
async def add_missing_to_grocery(recipe_id: int, payload: Optional[MissingToGroceryRequest] = None) -> dict:
    req = payload or MissingToGroceryRequest()
    settings = load_settings()
    now = utc_now_iso()
    added: list[str] = []
    skipped: list[str] = []
    pending_sync: list[tuple[int, str]] = []

    with db_session() as conn:
        row = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Recipe not found.")
        full = _load_full_recipe(conn, row)

        if req.ingredients:
            to_add = [s.strip() for s in req.ingredients if s and s.strip()]
        else:
            to_add = [
                (i.get("item_name") or i.get("raw_text") or "").strip()
                for i in full["ingredients"]
                if not i["in_pantry"] and (i.get("item_name") or i.get("raw_text") or "").strip()
            ]

        for name in to_add:
            existing = conn.execute(
                "SELECT id FROM grocery_queue WHERE LOWER(item_name) = LOWER(?) AND status = 'pending' LIMIT 1",
                (name,),
            ).fetchone()
            if existing:
                skipped.append(name)
                continue
            cur = conn.execute(
                """
                INSERT INTO grocery_queue (item_name, quantity, unit, status, ha_synced, ha_todo_entity, created_at)
                VALUES (?, 1, 'each', 'pending', 0, ?, ?)
                """,
                (name, settings.ha_todo_entity, now),
            )
            entry_id = int(cur.lastrowid)
            added.append(name)
            if req.sync_now and settings.ha_configured() and settings.ha_todo_entity:
                pending_sync.append((entry_id, format_grocery_label(name, 1, "each")))

    # Perform Home Assistant network calls outside the SQLite write lock
    if pending_sync:
        client = HomeAssistantClient(settings)
        sync_results: list[tuple[int, bool, Optional[str]]] = []
        for entry_id, label in pending_sync:
            try:
                await client.add_todo_item(settings.ha_todo_entity, label)
                sync_results.append((entry_id, True, None))
            except Exception as exc:
                sync_results.append((entry_id, False, str(exc)))
        with db_session() as conn:
            for entry_id, ok, err in sync_results:
                if ok:
                    conn.execute(
                        "UPDATE grocery_queue SET ha_synced = 1, synced_at = ?, last_error = NULL WHERE id = ?",
                        (utc_now_iso(), entry_id),
                    )
                else:
                    conn.execute("UPDATE grocery_queue SET last_error = ? WHERE id = ?", (err, entry_id))

    return {
        "added_count": len(added),
        "skipped_count": len(skipped),
        "added": added,
        "skipped": skipped,
        "message": (
            f"Added {len(added)} missing ingredient(s) to Grocery"
            + (f" ({len(skipped)} already listed)." if skipped else ".")
        ),
    }
