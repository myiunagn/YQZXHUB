"""初始化数据：默认管理员账号与点数商店目录。不再生成演示用户 / 演示游戏。"""
import json
import os

from werkzeug.security import generate_password_hash

DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = "Zly090408@"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TOKEN_ROOT = os.path.join(BASE_DIR, "static", "images", "token")

# folder -> (装备类型, 默认游戏/系列分类)
FOLDER_META = {
    "bg": ("background", "通用"),
    "tx": ("avatar", "通用"),
    "zybg": ("profile_bg", "通用"),
    "bq": ("emoticon", "通用"),
    "txk": ("frame", "通用"),
}


def seed_admin(conn):
    """仅创建默认管理员账号（论坛/商店均为空，由管理员自行创建内容）。"""
    if conn.execute("SELECT 1 FROM users WHERE username=?", (DEFAULT_ADMIN_USERNAME,)).fetchone():
        return
    conn.execute(
        "INSERT INTO users (username,password_hash,nickname,bio,hue,wallet_cents,is_admin) "
        "VALUES (?,?,?,?,?,?,1)",
        (DEFAULT_ADMIN_USERNAME, generate_password_hash(DEFAULT_ADMIN_PASSWORD),
         "管理员", "", 205, 50000))


def _seed_folder(conn, folder, meta_key="items"):
    """把一个 token 文件夹的 json 清单导入 shop_items（幂等，按 code 去重）。"""
    meta = FOLDER_META.get(folder)
    if not meta:
        return
    kind, default_category = meta
    directory = os.path.join(TOKEN_ROOT, folder)
    path = os.path.join(directory, "bg.json" if folder == "bg" else "setting.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, TypeError):
        return
    for row in (data.get(meta_key) or []):
        code = str(row.get("id") or "").strip()
        file_name = str(row.get("file") or "").strip()
        if not code or not file_name or os.path.basename(file_name) != file_name:
            continue
        if not os.path.isfile(os.path.join(directory, file_name)):
            continue
        if conn.execute("SELECT 1 FROM shop_items WHERE code=?", (code,)).fetchone():
            continue
        try:
            price = max(0, int(row.get("price") or 0))
        except (TypeError, ValueError):
            price = 0
        conn.execute(
            "INSERT INTO shop_items (code,name,description,kind,category,image_url,price,status,submitter_id) "
            "VALUES (?,?,?,?,?,?,?, 'approved', NULL)",
            (code, str(row.get("name") or code), str(row.get("description") or ""),
             kind, str(row.get("category") or default_category),
             "images/token/{}/{}".format(folder, file_name), price))


def seed_catalog(conn):
    """把 token 文件夹里的装饰资源导入点数商店物品目录（数据库驱动，按游戏/系列分类）。

    旧 point_items 占位商品不再使用，保留空表兼容历史库存。
    """
    for folder in ("bg", "tx", "zybg", "bq", "txk"):
        _seed_folder(conn, folder, "backgrounds" if folder == "bg" else "items")

    # 若已有游戏，补几条该游戏分类的示例物品（复用内置图），用于演示按游戏/系列分类。
    game = conn.execute("SELECT name FROM games ORDER BY id LIMIT 1").fetchone()
    if game is None:
        return
    game_name = game["name"]
    samples = [
        ("pvz_avatar", "{} 纪念头像".format(game_name), "背景：{}, 类型：头像。".format(game_name),
         "avatar", "images/token/tx/tx_2.png", 300),
        ("pvz_frame", "{} 纪念头像框".format(game_name), "背景：{}, 类型：头像框。".format(game_name),
         "frame", "images/token/txk/txk_2.png", 500),
        ("pvz_bg", "{} 主题背景".format(game_name), "背景：{}, 类型：全站背景。".format(game_name),
         "background", "images/token/bg/bg_3.jpg", 800),
    ]
    for code, name, desc, kind, image, price in samples:
        if conn.execute("SELECT 1 FROM shop_items WHERE code=?", (code,)).fetchone():
            continue
        conn.execute(
            "INSERT INTO shop_items (code,name,description,kind,category,image_url,price,status,submitter_id) "
            "VALUES (?,?,?,?,?,?,?, 'approved', NULL)",
            (code, name, desc, kind, game_name, image, price))
