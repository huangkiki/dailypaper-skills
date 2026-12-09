#!/usr/bin/env python3
"""Zotero SQLite query and collection management helper (cycle-safe)."""
from __future__ import annotations

import argparse, shutil, sqlite3, sys
from pathlib import Path

_SHARED_DIR = Path(__file__).resolve().parents[2] / "_shared"
if str(_SHARED_DIR) not in sys.path: sys.path.insert(0, str(_SHARED_DIR))
from user_config import temp_file_path, zotero_db_path, zotero_storage_dir

ZOTERO_DB, STORAGE_DIR = zotero_db_path(), zotero_storage_dir()
ZOTERO_DIR, TEMP_DB = ZOTERO_DB.parent, temp_file_path("zotero_readonly.sqlite")
_DATE_SUBQ = "(SELECT value FROM itemData id2 JOIN itemDataValues idv2 ON id2.valueID=idv2.valueID JOIN fields f2 ON id2.fieldID=f2.fieldID WHERE id2.itemID=i.itemID AND f2.fieldName='date' LIMIT 1)"
_ITEM_JOIN = "FROM items i JOIN itemData id ON i.itemID=id.itemID JOIN itemDataValues idv ON id.valueID=idv.valueID JOIN fields f ON id.fieldID=f.fieldID "


def copy_db() -> sqlite3.Connection:
    shutil.copy(ZOTERO_DB, TEMP_DB); return sqlite3.connect(TEMP_DB)


def load_collections_map(conn: sqlite3.Connection) -> dict[int, dict]:
    return {cid: {"name": name, "parent": pid} for cid, name, pid in conn.execute("SELECT collectionID, collectionName, parentCollectionID FROM collections")}


def collection_path_from_map(collections: dict[int, dict], collection_id: int) -> str:
    parts, cur, seen = [], collection_id, set()
    while cur and cur not in seen and cur in collections:
        seen.add(cur); parts.append(collections[cur]["name"]); cur = collections[cur]["parent"]
    return "/".join(reversed(parts))


def get_all_child_collections(conn: sqlite3.Connection, collection_id: int) -> list[int]:
    children: dict[int | None, list[int]] = {}
    for cid, pid in conn.execute("SELECT collectionID, parentCollectionID FROM collections"): children.setdefault(pid, []).append(cid)
    res, seen, stack = [], set(), [collection_id]
    while stack:
        cur = stack.pop()
        if cur not in seen: seen.add(cur); res.append(cur); stack.extend(reversed(children.get(cur, ())))
    return res


def get_collection_path(conn: sqlite3.Connection, collection_id: int) -> str: return collection_path_from_map(load_collections_map(conn), collection_id)


def get_item_fields(conn: sqlite3.Connection, item_id: int) -> dict[str, str]:
    return dict(conn.execute("SELECT f.fieldName, idv.value FROM itemData id JOIN fields f ON id.fieldID=f.fieldID JOIN itemDataValues idv ON id.valueID=idv.valueID WHERE id.itemID=?", (item_id,)).fetchall())


def query_collection_items(conn: sqlite3.Connection, cids: list[int], with_date: bool = False) -> list:
    ph = ",".join("?" * len(cids))
    return conn.execute(
        f"SELECT DISTINCT i.itemID, idv.value{f', {_DATE_SUBQ} AS d' if with_date else ''} "
        f"{_ITEM_JOIN}JOIN collectionItems ci ON i.itemID=ci.itemID "
        f"WHERE ci.collectionID IN ({ph}) AND f.fieldName='title' AND i.itemTypeID!=14" + (" ORDER BY d DESC" if with_date else ""), cids,
    ).fetchall()


def query_pdf_attachment(conn: sqlite3.Connection, item_id: int, storage_dir: Path | str | None = None) -> tuple[Path | None, str]:
    row = conn.execute(
        "SELECT ia.path, items.key, (SELECT value FROM itemData id JOIN itemDataValues idv ON id.valueID=idv.valueID JOIN fields f ON id.fieldID=f.fieldID WHERE id.itemID=ia.parentItemID AND f.fieldName='title') "
        "FROM itemAttachments ia JOIN items ON ia.itemID=items.itemID WHERE ia.parentItemID=? AND ia.contentType='application/pdf'", (item_id,),
    ).fetchone()
    return (Path(storage_dir or STORAGE_DIR) / row[1] / row[0].removeprefix("storage:"), row[2] or "") if (row and row[0] and row[0].startswith("storage:")) else (None, "")


def _print_items(rows) -> None:
    print("ItemID\t| 日期\t\t| 标题\n" + "-" * 80)
    for iid, title, dt in rows: print(f"{iid}\t| {(dt or 'N/A')[:10]}\t| {(title or '')[:50]}")


def list_collections(conn: sqlite3.Connection) -> None:
    print("ID\t| 分类名称\t\t\t| 父分类\t| 文献数\n" + "-" * 70)
    for cid, name, pid, cnt in conn.execute("SELECT c.collectionID, c.collectionName, c.parentCollectionID, COUNT(ci.itemID) FROM collections c LEFT JOIN collectionItems ci ON c.collectionID=ci.collectionID GROUP BY c.collectionID ORDER BY c.parentCollectionID NULLS FIRST, c.collectionName"):
        print(f"{cid}\t| {(name or '')[:24]:24}\t| {str(pid) if pid else '根目录':8}\t| {cnt}")


def list_papers_in_collection(conn: sqlite3.Connection, collection_id: int, recursive: bool = False) -> None:
    cids = get_all_child_collections(conn, collection_id) if recursive else [collection_id]
    if recursive: print(f"(递归查询，包含 {len(cids)} 个分类)")
    _print_items(query_collection_items(conn, cids, with_date=True))


def search_paper(conn: sqlite3.Connection, keyword: str) -> None:
    rows = conn.execute(f"SELECT i.itemID, idv.value, {_DATE_SUBQ} AS d {_ITEM_JOIN}WHERE f.fieldName='title' AND i.itemTypeID!=14 AND idv.value LIKE ? ORDER BY d DESC LIMIT 20", (f"%{keyword}%",)).fetchall()
    print(f"搜索: '{keyword}'"); _print_items(rows)


def get_pdf_path(conn: sqlite3.Connection, item_id: int) -> str | None:
    full, title = query_pdf_attachment(conn, item_id)
    if full: print(f"标题: {title}\nPDF路径: {full}\n文件存在: {'Yes' if full.exists() else 'No'}"); return str(full) if full.exists() else None
    print(f"未找到 itemID={item_id} 的 PDF 附件"); return None


def get_item_collections(conn: sqlite3.Connection, item_id: int) -> list:
    return conn.execute("SELECT c.collectionID, c.collectionName FROM collections c JOIN collectionItems ci ON c.collectionID=ci.collectionID WHERE ci.itemID=?", (item_id,)).fetchall()


def add_to_collection_db(item_id: int, collection_id: int) -> bool:
    with sqlite3.connect(ZOTERO_DB) as conn:
        if conn.execute("SELECT 1 FROM collectionItems WHERE collectionID=? AND itemID=?", (collection_id, item_id)).fetchone(): return False
        conn.execute("INSERT INTO collectionItems (collectionID, itemID, orderIndex) VALUES (?, ?, 0)", (collection_id, item_id)); return True


def remove_from_collection_db(item_id: int, collection_id: int) -> bool:
    with sqlite3.connect(ZOTERO_DB) as conn: return conn.execute("DELETE FROM collectionItems WHERE collectionID=? AND itemID=?", (collection_id, item_id)).rowcount > 0


def move_to_collection(item_id: int, new_collection_id: int, old_collection_id: int | None = None) -> None:
    add_to_collection_db(item_id, new_collection_id)
    if old_collection_id: remove_from_collection_db(item_id, old_collection_id)


def find_collection_by_name(conn: sqlite3.Connection, name: str) -> list:
    cmap, rows = load_collections_map(conn), conn.execute("SELECT collectionID, collectionName, parentCollectionID FROM collections WHERE collectionName LIKE ?", (f"%{name}%",)).fetchall()
    for r in rows: print(f"ID: {r[0]}, 路径: {collection_path_from_map(cmap, r[0])}")
    return rows


def get_paper_info(conn: sqlite3.Connection, item_id: int) -> dict:
    fields, cols, cmap = get_item_fields(conn, item_id), get_item_collections(conn, item_id), load_collections_map(conn)
    title, cpaths = fields.get("title", "Unknown"), [collection_path_from_map(cmap, c[0]) for c in cols]
    print(f"ItemID: {item_id}\n标题: {title}\n日期: {fields.get('date', 'N/A')}\nURL: {fields.get('url', 'N/A')}\n所在分类: {', '.join(cpaths) or '无'}")
    return {"item_id": item_id, "title": title, "fields": fields, "collections": cols, "collection_paths": cpaths}


def main() -> None:
    p = argparse.ArgumentParser(description="Zotero 数据库查询工具"); sub = p.add_subparsers(dest="command")
    sub.add_parser("collections")
    pp = sub.add_parser("papers"); pp.add_argument("collection_id", type=int); pp.add_argument("--recursive", "-r", action="store_true")
    sub.add_parser("search").add_argument("keyword"); sub.add_parser("pdf").add_argument("item_id", type=int); sub.add_parser("info").add_argument("item_id", type=int); sub.add_parser("find-collection").add_argument("name")
    for cmd in ("add-to-collection", "remove-from-collection"): c = sub.add_parser(cmd); c.add_argument("item_id", type=int); c.add_argument("collection_id", type=int)
    mp = sub.add_parser("move"); mp.add_argument("item_id", type=int); mp.add_argument("new_collection_id", type=int); mp.add_argument("--from", dest="old_collection_id", type=int)
    args = p.parse_args()
    if not ZOTERO_DB.exists(): print(f"Zotero 数据库不存在: {ZOTERO_DB}"); return
    with copy_db() as conn:
        ({"collections": lambda: list_collections(conn), "papers": lambda: list_papers_in_collection(conn, args.collection_id, recursive=args.recursive),
          "search": lambda: search_paper(conn, args.keyword), "pdf": lambda: get_pdf_path(conn, args.item_id), "info": lambda: get_paper_info(conn, args.item_id),
          "find-collection": lambda: find_collection_by_name(conn, args.name), "add-to-collection": lambda: add_to_collection_db(args.item_id, args.collection_id),
          "remove-from-collection": lambda: remove_from_collection_db(args.item_id, args.collection_id), "move": lambda: move_to_collection(args.item_id, args.new_collection_id, args.old_collection_id)}.get(args.command) or p.print_help)()


if __name__ == "__main__":
    main()
