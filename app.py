"""YQZXHUB NEXT 游戏商店 —— 仿 Steam 商店界面与功能的 Flask 1.1 应用（Python 3.7）。"""
import functools
import hashlib
import io
import json
import math
import os
import random
import re
import secrets
import time
import zipfile
from datetime import date, datetime, timedelta
from urllib.parse import quote
from xml.sax.saxutils import escape as xml_escape

from flask import (Flask, Response, abort, flash, g, get_flashed_messages, jsonify,
                   redirect, render_template, request, send_file, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

# art.py 的自动美术渲染已停用（改为开发者上传素材 + 静态占位图）
from db import close_db, get_db, init_db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)
BUILD_MAX_BYTES = 2 * 1024 * 1024 * 1024  # 版本管理：单个文件包上限 2GB
CLOUD_VERSION_KEEP = 5  # 云存档：每个存档保留的历史版本数量
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY") or "dev-change-me-yqzx",
    DATABASE=os.path.join(BASE_DIR, "store.db"),
    SEND_FILE_MAX_AGE_DEFAULT=3600,
    MAX_CONTENT_LENGTH=BUILD_MAX_BYTES + 16 * 1024 * 1024,
)
UPLOAD_ROOT = os.path.join(BASE_DIR, "uploads", "builds")
MEDIA_ROOT = os.path.join(BASE_DIR, "uploads", "media")
AVATAR_ROOT = os.path.join(BASE_DIR, "uploads", "avatars")
APP_DATA_ROOT = os.path.join(BASE_DIR, "uploads", "apps")
AVATAR_MAX_BYTES = 4 * 1024 * 1024
AVATAR_SIZE = 256


def _app_settings_path(gid):
    """返回某游戏客户端配置文件的路径。
    """
    return os.path.join(APP_DATA_ROOT, str(int(gid)), "settings.json")


def current_build_row(db, appid):
    """商店当前上架的版本包：优先 games.current_build_id，否则最新的已发布正式版本。"""
    row = db.execute(
        "SELECT b.* FROM builds b JOIN games g ON g.id=b.game_id "
        "WHERE b.game_id=? AND g.current_build_id IS NOT NULL AND b.id=g.current_build_id "
        "AND b.stored_name!='' LIMIT 1", (appid,)).fetchone()
    if row is not None:
        return row
    return db.execute(
        "SELECT * FROM builds WHERE game_id=? AND branch='default' AND status='published' "
        "AND stored_name!='' ORDER BY id DESC LIMIT 1", (appid,)).fetchone()


def current_build_for_user(db, appid, user_id):
    """按灰度百分比给特定用户选版本：未命中灰度时回退到上一个全量版本。
    没有显式指定 current_build_id 时走 default 分支最新发布版本（灰度同样生效）。"""
    row = db.execute(
        "SELECT b.* FROM builds b JOIN games g ON g.id=b.game_id "
        "WHERE b.game_id=? AND g.current_build_id IS NOT NULL AND g.current_build_id=b.id "
        "AND b.stored_name!='' AND b.status='published' LIMIT 1", (appid,)).fetchone()
    if row is None:
        row = db.execute(
            "SELECT * FROM builds WHERE game_id=? AND branch='default' AND status='published' "
            "AND stored_name!='' ORDER BY id DESC LIMIT 1", (appid,)).fetchone()
    if row is None:
        return None
    rollout = row["rollout_percent"] if "rollout_percent" in row.keys() else 100
    rollout = 100 if rollout is None else rollout
    if rollout >= 100:
        return row
    # 稳定哈希：同一用户始终命中或不命中，避免每次下载结果不同
    bucket = (abs(hash("{}:{}".format(appid, user_id))) % 100) + 1
    if bucket <= rollout:
        return row
    fallback = db.execute(
        "SELECT * FROM builds WHERE game_id=? AND id!=? AND branch='default' AND status='published' "
        "AND stored_name!='' AND COALESCE(rollout_percent,100)>=100 ORDER BY id DESC LIMIT 1",
        (appid, row["id"])).fetchone()
    return fallback or row


def _app_settings_payload(gid):
    """把一个应用的文件包与商店信息汇总成 settings.json 的结构。"""
    db = get_db()
    game = db.execute("SELECT * FROM games WHERE id=?", (gid,)).fetchone()
    if game is None:
        return None
    builds = db.execute("SELECT * FROM builds WHERE game_id=? ORDER BY id DESC", (gid,)).fetchall()
    packages = [{
        "id": b["id"], "version": b["version"], "channel": b["branch"], "status": b["status"],
        "filename": b["filename"], "stored_name": b["stored_name"] if "stored_name" in b.keys() else "",
        "filesize": b["filesize"] if "filesize" in b.keys() else 0,
        "method": b["install_method"] if "install_method" in b.keys() else "archive",
        "installer_args": b["installer_args"] if "installer_args" in b.keys() else "",
        "launch_exe": b["launch_exe"] if "launch_exe" in b.keys() else "",
        "notes": b["notes"], "created_at": b["created_at"],
    } for b in builds]
    default_pkgs = [p for p in packages if p["channel"] == "default" and p["status"] == "published"]
    latest = default_pkgs[0]["version"] if default_pkgs else (packages[0]["version"] if packages else "")
    current = current_build_row(db, gid)
    try:
        min_req = json.loads(game["min_req"] or "{}")
        rec_req = json.loads(game["rec_req"] or "{}")
    except ValueError:
        min_req, rec_req = {}, {}
    sdk = db.execute("SELECT * FROM sdk_settings WHERE game_id=?", (gid,)).fetchone()
    return {
        "appid": game["id"],
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "website": {
            "name": game["name"], "short_desc": game["short_desc"], "about": game["about"],
            "developer": game["developer"], "publisher": game["publisher"],
            "tags": [t for t in (game["tags"] or "").split(",") if t],
            "product_type": game["product_type"], "coming_soon": bool(game["coming_soon"]),
            "featured": bool(game["featured"]), "release_date": game["release_date"],
            "languages": game["languages"], "features": game["features"],
            "os": [o for o in (game["os"] or "").split(",") if o],
            "min_req": min_req, "rec_req": rec_req,
            "status": game["status"] if "status" in game.keys() else "approved",
            "review_note": game["review_note"] if "review_note" in game.keys() else "",
            "logo": {
                "mode": game["logo_mode"] if "logo_mode" in game.keys() else "text",
                "text": game["logo_text"] if "logo_text" in game.keys() else "",
                "size": game["logo_size"] if "logo_size" in game.keys() else 40,
                "x": game["logo_x"] if "logo_x" in game.keys() else 6,
                "y": game["logo_y"] if "logo_y" in game.keys() else 55,
            },
        },
        "version": {
            "latest": latest,
            "default_channel": default_pkgs[0]["version"] if default_pkgs else "",
            "packages": len(packages),
            "current_build_id": current["id"] if current else None,
            "current_version": current["version"] if current else "",
        },
        "packages": packages,
        "sdk": ({
            "launch_exe": sdk["launch_exe"], "launch_args": sdk["launch_args"],
            "prereq": sdk["prereq"], "save_dir": sdk["save_dir"] if "save_dir" in sdk.keys() else "",
            "save_paths": [p for p in (sdk["save_paths"] if "save_paths" in sdk.keys() else "").splitlines() if p.strip()],
            "save_mode": sdk["save_mode"] if "save_mode" in sdk.keys() else "both",
            "cloud_enabled": bool(sdk["cloud_enabled"]),
            "cloud_root": sdk["cloud_root"] if "cloud_root" in sdk.keys() else "saves",
            "cloud_quota": sdk["cloud_quota"] if "cloud_quota" in sdk.keys() else 10485760,
        } if sdk else None),
    }


def _write_app_settings(gid):
    """把当前应用的文件包与商店信息写入 uploads/apps/<appid>/settings.json。"""
    data = _app_settings_payload(gid)
    if data is None:
        return None
    path = _app_settings_path(gid)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError:
        return None
    return path
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
VIDEO_EXTS = {".mp4", ".webm"}
MEDIA_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".mp4": "video/mp4", ".webm": "video/webm",
}
ART_SLOT = {"main": "home", "header": "store", "capsule": "store", "vertical": "store", "tile": "store", "library": "library"}
BUILD_EXTS = {".zip", ".7z", ".txt", ".json", ".bin", ".pak", ".exe", ".msi", ".bat", ".cmd"}
app.teardown_appcontext(close_db)

CATEGORY_TILES = [("动作", 0), ("角色扮演", 280), ("策略", 210), ("模拟", 120), ("生存", 20),
                  ("恐怖", 340), ("竞速", 40), ("体育", 160), ("解谜", 250), ("独立", 190),
                  ("科幻", 230), ("休闲", 90)]
SORTS = {
    "relevance": ("相关度", "sales DESC"),
    "released": ("发行日期", "release_date DESC"),
    "name": ("名称", "name COLLATE NOCASE ASC"),
    "price_asc": ("点数从低到高", "final_cents ASC"),
    "price_desc": ("点数从高到低", "final_cents DESC"),
    "reviews": ("用户评测", "(positive * 1.0 / (positive + negative + 1)) DESC"),
}
PAGE_SIZE = 15
GAME_COLS = "*, (price_cents * (100 - discount) / 100) AS final_cents"


# ---------------------------------------------------------------- 工具函数
def fmt_price(points):
    """商店与点数商店统一用点数，不再显示货币。"""
    if points is None:
        return ""
    if int(points) == 0:
        return "免费开玩"
    return "{:,} 点".format(int(points))


def add_points(db, uid, delta, reason):
    """给用户点数账户增减点数并记录流水。
    """
    db.execute("UPDATE users SET wallet_cents = wallet_cents + ? WHERE id=?", (delta, uid))
    db.execute("INSERT INTO point_log (user_id, delta, reason) VALUES (?,?,?)", (uid, delta, reason))


# ---------------------------------------------------------------- 站点设置 / 权限开关 / 等级经验
# 首页板块定义：管理员可在后台设置显隐与排序，key 与 index.html 的板块一一对应。
HOME_SECTIONS = [
    ("featured", "精选轮播"), ("recommended", "为你推荐"), ("event_banner", "活动横幅"),
    ("points_home", "点数商店精选"), ("specials", "折扣与活动"), ("tags", "热门分类"),
    ("new", "新品与热门"), ("tabs", "分类标签页"), ("categories", "分类磁贴"),
    ("software", "软件专区"),
]
# 权限开关定义：(key, 名称, 默认是否开启)。管理员可在后台一键关闭对应功能。
PERMISSION_FLAGS = [
    ("web_download", "网页端游戏下载", True),
    ("client_download", "客户端安装包下载", True),
    ("client_api", "客户端 API（/api/client）", True),
    ("yqzxwork_api", "yqzxhubwork API", True),
    ("registration", "用户注册", True),
    ("community", "社区发帖与回复", True),
    ("reviews", "游戏评测发布", True),
    ("points_shop", "点数商店兑换", True),
    ("developer_apply", "开发者入驻申请", True),
]
# 默认主题样式：黑白灰简洁风格，管理员可覆盖 accent 与圆角等。
DEFAULT_THEME = {"accent": "#ffffff", "radius": 12, "bg_page": "#0d0d0d"}
# 默认积分/经验规则，对应需求：登录100、发评论50、社区发文200、游戏被下载400（给开发者）；
# 签到50、连签100；评论与社区每日经验上限200；200 经验升 1 级。经验来源默认与点数一致。
DEFAULT_POINTS_RULES = {
    "login": 100, "review": 50, "reply": 50, "topic": 200, "download_dev": 400,
    "signin": 50, "signin_streak": 100,
    "exp_login": 100, "exp_review": 50, "exp_reply": 50, "exp_topic": 200,
    "exp_download_dev": 400, "exp_signin": 50, "exp_signin_streak": 100,
    "exp_per_level": 200, "daily_exp_cap": 200,
}


def get_setting(key, default=""):
    """读取一个站点设置项；不存在时返回默认值。"""
    row = get_db().execute("SELECT value FROM site_settings WHERE key=?", (key,)).fetchone()
    return row[0] if row is not None else default


def set_setting(key, value):
    """写入一个站点设置项（upsert）。"""
    get_db().execute(
        "INSERT INTO site_settings (key, value) VALUES (?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def get_json_setting(key, default):
    """读取 JSON 类型的站点设置，解析失败时返回默认值。"""
    raw = get_setting(key, "")
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


def permission_enabled(name):
    """判断某个权限开关是否开启：未配置时按 PERMISSION_FLAGS 的默认值。"""
    flags = get_json_setting("permissions", {})
    if name in flags:
        return bool(flags[name])
    for key, _label, default in PERMISSION_FLAGS:
        if key == name:
            return default
    return True


def points_rules():
    """返回积分/经验规则，管理员覆盖项与默认值合并。"""
    rules = dict(DEFAULT_POINTS_RULES)
    custom = get_json_setting("points_rules", {})
    if isinstance(custom, dict):
        for key in rules:
            try:
                rules[key] = int(custom[key])
            except (KeyError, TypeError, ValueError):
                pass
    return rules


def active_home_sections():
    """返回首页启用的板块 key 列表（保持管理员设定的顺序）。"""
    configured = get_json_setting("home_sections", [])
    keys = [k for k, _ in HOME_SECTIONS]
    if not isinstance(configured, list) or not configured:
        return keys
    return [k for k in configured if k in keys]


def theme_css():
    """根据管理员主题设置生成覆盖 :root 变量的 CSS 文本。"""
    theme = get_json_setting("theme", {})
    if not isinstance(theme, dict):
        return ""
    accent = str(theme.get("accent") or "").strip()
    radius = theme.get("radius")
    bg_page = str(theme.get("bg_page") or "").strip()
    # 仅接受安全颜色值，避免注入。
    safe_color = re.compile(r"^#[0-9a-fA-F]{3,8}$")
    parts = []
    if safe_color.match(accent):
        parts.append("--accent:%s" % accent)
    if safe_color.match(bg_page):
        parts.append("--bg-page:%s" % bg_page)
    try:
        radius = int(radius)
        if 0 <= radius <= 40:
            parts.append("--radius:%dpx" % radius)
    except (TypeError, ValueError):
        pass
    return ":root{%s}" % "".join(parts) if parts else ""


def add_exp(db, uid, delta, reason, community=False):
    """给用户增加经验值并记录流水。
    community=True 时受“评论/社区每日经验上限”约束，超出部分自动截断。
    """
    if not uid or not delta:
        return 0
    if community:
        rules = points_rules()
        cap = rules["daily_exp_cap"]
        used = db.execute(
            "SELECT COALESCE(SUM(delta),0) FROM exp_log WHERE user_id=? "
            "AND reason IN ('发评论','社区回复','社区发文') "
            "AND substr(created_at,1,10)=date('now','localtime')", (uid,)).fetchone()[0]
        delta = min(delta, max(0, cap - int(used)))
        if delta <= 0:
            return 0
    db.execute("INSERT INTO exp_log (user_id, delta, reason) VALUES (?,?,?)", (uid, delta, reason))
    db.execute("UPDATE users SET exp=exp+? WHERE id=?", (delta, uid))
    recalc_level(db, uid)
    return delta


def recalc_level(db, uid):
    """按经验值重算用户等级：200 经验升 1 级（每级经验可在后台配置）。"""
    rules = points_rules()
    per = max(1, rules["exp_per_level"])
    exp = db.execute("SELECT exp FROM users WHERE id=?", (uid,)).fetchone()
    if exp is None:
        return 1
    level = 1 + int(exp[0] or 0) // per
    db.execute("UPDATE users SET level=? WHERE id=?", (level, uid))
    return level


def level_info(user):
    """返回 (等级, 当前级进度 0~1, 等级颜色)，供个人页与客户端复用。"""
    rules = points_rules()
    per = max(1, rules["exp_per_level"])
    exp = int(user["exp"] if "exp" in user.keys() else 0)
    level = 1 + exp // per
    progress = min(1.0, max(0.0, (exp % per) / float(per)))
    color = LEVEL_COLORS[(level - 1) % len(LEVEL_COLORS)]
    return level, progress, color


POINT_KINDS = [
    ("background", "全站背景"),
    ("avatar", "头像"),
    ("profile_bg", "个人主页背景"),
    ("emoticon", "表情"),
    ("frame", "头像框"),
]
# kind -> token 文件夹（用于商店筛选）
KIND_TO_FOLDER = {
    "avatar": "tx",
    "profile_bg": "zybg",
    "emoticon": "bq",
    "frame": "txk",
}

# ---------------------------------------------------------------- 点数商店物品（数据库驱动，按游戏/系列分类）
# 兼容历史：文件夹图片作为缺省图床；新增物品由开发者/管理员提交，图片上传到 static/images/shop_items。
TOKEN_ROOT = os.path.join(BASE_DIR, "static", "images", "token")
SHOP_ITEM_ROOT = os.path.join(BASE_DIR, "static", "images", "shop_items")
BACKGROUND_DIR = os.path.join(TOKEN_ROOT, "bg")

# folder -> (展示名, users 装备字段, 商店 kind)
TOKEN_FOLDERS = {
    "tx": ("头像", "equip_tx", "avatar"),
    "zybg": ("个人主页背景", "equip_zybg", "profile_bg"),
    "bq": ("表情", "equip_bq", "emoticon"),
    "txk": ("头像框", "equip_txk", "frame"),
}
# kind -> folder（含 background）
KIND_TO_FOLDER_ALL = dict(KIND_TO_FOLDER)
KIND_TO_FOLDER_ALL["background"] = "bg"
# kind -> 展示名
KIND_LABELS = {k: label for k, label in POINT_KINDS}
KIND_LABELS["background"] = "全站背景"


def _shop_item_url(row):
    """由 image_url 生成可访问的图片地址。"""
    image_url = row["image_url"] if "image_url" in row.keys() else ""
    if not image_url:
        return ""
    if image_url.startswith("http://") or image_url.startswith("https://") or image_url.startswith("/"):
        return image_url
    return url_for("static", filename=image_url)


def _shop_item_view(row, folder=None):
    """把 shop_items 的一行转成模板友好的 dict。"""
    if row is None:
        return None
    d = dict(row)
    kind = d.get("kind") or "avatar"
    d["folder"] = folder or KIND_TO_FOLDER_ALL.get(kind, "tx")
    d["file"] = os.path.basename(d.get("image_url") or "")
    d["kind_label"] = KIND_LABELS.get(kind, kind)
    d["price"] = max(0, int(d.get("price") or 0))
    d["url"] = _shop_item_url(row)
    return d


def load_shop_items(category=None, kind=None, status="approved"):
    """从数据库读取点数商店物品，可按游戏/系列、kind、状态筛选。"""
    db = get_db()
    where = ["status=?"]
    params = [status]
    if category:
        where.append("category=?")
        params.append(category)
    if kind:
        where.append("kind=?")
        params.append(kind)
    rows = db.execute(
        "SELECT * FROM shop_items WHERE {} ORDER BY category, id".format(" AND ".join(where)),
        params).fetchall()
    return [_shop_item_view(r) for r in rows]


def shop_item_by_code(code, status="approved"):
    """按唯一编号查询点数商店物品。
    """
    row = get_db().execute(
        "SELECT * FROM shop_items WHERE code=? AND status=?", (code, status)).fetchone()
    return _shop_item_view(row) if row else None


def shop_categories():
    """商店里已上架物品用到的全部游戏/系列分类。"""
    rows = get_db().execute(
        "SELECT DISTINCT category FROM shop_items WHERE status='approved' AND category!='' "
        "ORDER BY category").fetchall()
    return [r[0] for r in rows]


def load_backgrounds():
    """从 JSON 清单加载全站背景资源（按文件修改时间缓存）。
    """
    return load_shop_items(kind="background")


def background_by_id(bg_id):
    """按编号查询全站背景。
    """
    return shop_item_by_code(bg_id)


def load_token_items(folder):
    """按文件夹加载四类 token 资源（从数据库读取，装备逻辑沿用）。"""
    if folder not in TOKEN_FOLDERS:
        return []
    return load_shop_items(kind=TOKEN_FOLDERS[folder][2])


def token_item_by_id(folder, item_id):
    """在指定文件夹内按编号查询装饰资源。
    """
    item = shop_item_by_code(item_id)
    if item and item["kind"] == TOKEN_FOLDERS.get(folder, (None, None, None))[2]:
        return item
    return None


def token_owns(db, uid, folder, item_id):
    """判断用户是否已拥有某件装饰资源。
    """
    return db.execute(
        "SELECT 1 FROM token_owns WHERE user_id=? AND folder=? AND item_id=?",
        (uid, folder, item_id)).fetchone() is not None


def equipped_token(user, folder):
    """用户当前装备的某类 token 资源（返回 resource dict 或 None）。"""
    if user is None or folder not in TOKEN_FOLDERS:
        return None
    keys = user.keys() if hasattr(user, "keys") else user
    field = TOKEN_FOLDERS[folder][1]
    if field not in keys:
        return None
    iid = user[field] or ""
    return token_item_by_id(folder, iid) if iid else None


def is_developer(uid):
    """有已通过审核的开发者档案（developers.owner_id, status='approved'）即视为开发者。"""
    if not uid:
        return False
    return get_db().execute(
        "SELECT 1 FROM developers WHERE owner_id=? AND status='approved' LIMIT 1", (uid,)).fetchone() is not None


def resolve_frame(uid, is_admin, choice, developer=None):
    """头像框优先级：用户自选 > 管理员 > 开发者。

    返回 ''（无）、'admin'、'developer' 或 'item:<点数物品id>'。
    """
    choice = choice or ""
    if choice == "none":
        return ""
    if developer is None:
        developer = is_developer(uid)
    if choice == "admin":
        if is_admin:
            return "admin"
        return "developer" if developer else ""
    if choice == "developer":
        if developer:
            return "developer"
        return "admin" if is_admin else ""
    if choice.startswith("item:"):
        iid = choice.split(":", 1)[1]
        if iid.isdigit() and get_db().execute(
                "SELECT 1 FROM point_inventory inv JOIN point_items i ON i.id=inv.item_id "
                "WHERE inv.user_id=? AND inv.item_id=? AND i.kind='frame'",
                (uid, int(iid))).fetchone():
            return "item:" + iid
    # 默认按身份
    if is_admin:
        return "admin"
    if developer:
        return "developer"
    return ""


def frame_of(user):
    """给模板用：返回用户的头像框键（row 或 dict 均可）。"""
    if user is None:
        return ""
    keys = user.keys() if hasattr(user, "keys") else user
    try:
        uid = user["id"]
    except (KeyError, TypeError, IndexError):
        return ""
    is_admin = bool(user["is_admin"]) if "is_admin" in keys else False
    choice = (user["frame"] or "") if "frame" in keys else ""
    return resolve_frame(uid, is_admin, choice)


def frame_css_key(frame_key):
    """把 frame key 转成模板里的 CSS 类后缀：admin / dev / item。"""
    if frame_key == "admin":
        return "admin"
    if frame_key == "developer":
        return "dev"
    if frame_key.startswith("item:"):
        return "item"
    return ""


def frame_hue(user):
    """点数商店边框物品的色相（用于描边环颜色），非物品边框返回 None。"""
    if user is None:
        return None
    f = frame_of(user)
    if not f.startswith("item:"):
        return None
    iid = f.split(":", 1)[1]
    if not iid.isdigit():
        return None
    row = get_db().execute("SELECT hue FROM point_items WHERE id=?", (int(iid),)).fetchone()
    return row["hue"] if row else None


def user_page_bg(user):
    """当前用户装备的全站页面背景（bg.json 中的一条），未装备返回 None。"""
    if user is None:
        return None
    keys = user.keys() if hasattr(user, "keys") else user
    if "background" not in keys:
        return None
    bid = user["background"] or ""
    return background_by_id(bid) if bid else None


def review_summary(pos, neg):
    """按 Steam 的评测分级规则返回 (文案, css 类)。"""
    total = pos + neg
    if total == 0:
        return "无用户评测", "none"
    if total < 10:
        return "{} 篇用户评测".format(total), "mixed"
    pct = pos * 100.0 / total
    if pct >= 80:
        if pct >= 95 and total >= 500:
            return "好评如潮", "positive"
        if total >= 50:
            return "特别好评", "positive"
        return "好评", "positive"
    if pct >= 70:
        return "多半好评", "positive"
    if pct >= 40:
        return "褒贬不一", "mixed"
    if pct >= 20:
        return "多半差评", "negative"
    if total >= 500:
        return "差评如潮", "negative"
    return "差评", "negative"


def game_view(row):
    """把 sqlite Row 转成模板友好的 dict。"""
    if row is None:
        return None
    gm = dict(row)
    gm["tags_list"] = [t for t in gm["tags"].split(",") if t]
    gm["final_cents"] = gm["price_cents"] * (100 - gm["discount"]) // 100
    gm["review_text"], gm["review_class"] = review_summary(gm["positive"], gm["negative"])
    gm["review_total"] = gm["positive"] + gm["negative"]
    gm["review_pct"] = int(round(gm["positive"] * 100.0 / gm["review_total"])) if gm["review_total"] else 0
    d = datetime.strptime(gm["release_date"], "%Y-%m-%d").date()
    gm["release_text"] = "{} 年 {} 月 {} 日".format(d.year, d.month, d.day)
    gm["product_type"] = gm.get("product_type") or "game"
    gm["kind_label"] = "软件" if gm["product_type"] == "software" else "游戏"
    gm["os_list"] = gm["os"].split(",")
    gm["about_html"] = "".join("<p>{}</p>".format(p) for p in (gm["about"] or "").split("\n") if p.strip())
    try:
        gm["min_req_map"] = json.loads(gm["min_req"] or "{}")
        gm["rec_req_map"] = json.loads(gm["rec_req"] or "{}")
    except ValueError:
        gm["min_req_map"], gm["rec_req_map"] = {}, {}
    return gm


def query_games(where="1=1", params=(), order="sales DESC", limit=None, offset=0, include_unapproved=False):
    """商店查询默认只返回已通过审核的游戏。"""
    visibility = "1=1" if include_unapproved else "status='approved'"
    sql = "SELECT {} FROM games WHERE {} AND ({}) ORDER BY {}".format(GAME_COLS, visibility, where, order)
    if limit:
        sql += " LIMIT {} OFFSET {}".format(int(limit), int(offset))
    return [game_view(r) for r in get_db().execute(sql, params).fetchall()]


def get_game(gid):
    """按编号查询单个游戏，不存在时返回 404。
    """
    row = get_db().execute("SELECT {} FROM games WHERE id=?".format(GAME_COLS), (gid,)).fetchone()
    if row is None:
        abort(404)
    return game_view(row)


def chunks(items, n):
    """把列表按指定长度切分为多段。
    """
    return [items[i:i + n] for i in range(0, len(items), n)]


def login_required(view):
    """登录校验装饰器：未登录时跳转登录页。
    """
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        """包装原视图：校验登录状态，通过则执行原函数。"""
        if g.user is None:
            if request.is_json or request.path.startswith("/api/"):
                return jsonify(ok=False, login=url_for("login", next=request.referrer or "/")), 401
            flash("请先登录。", "info")
            return redirect(url_for("login", next=request.full_path))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    """管理员校验装饰器：非管理员返回 403。
    """
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        """包装原视图：校验管理员身份，通过则执行原函数。"""
        if g.user is None:
            flash("请先登录。", "info")
            return redirect(url_for("login", next=request.full_path))
        if not g.user["is_admin"]:
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def cart_ids():
    """从会话中读取购物车游戏编号集合。
    """
    return session.get("cart", [])


def owned_ids():
    """读取当前用户已拥有的游戏编号集合。
    """
    if g.user is None:
        return set()
    return {r[0] for r in get_db().execute("SELECT game_id FROM library WHERE user_id=?", (g.user["id"],))}


def wish_ids():
    """读取当前用户心愿单游戏编号集合。
    """
    if g.user is None:
        return set()
    return {r[0] for r in get_db().execute("SELECT game_id FROM wishlist WHERE user_id=?", (g.user["id"],))}


def back(default="index"):
    """获取安全的返回地址（仅允许站内相对路径）。
    """
    nxt = request.form.get("next") or request.referrer
    if nxt and nxt.startswith(request.host_url) or (nxt and nxt.startswith("/")):
        return redirect(nxt)
    return redirect(url_for(default))


# ---------------------------------------------------------------- 请求钩子
def needs_setup():
    """系统是否处于首次初始化状态：尚无任何管理员账号。

    返回 True 时，除 /setup 与静态资源外的所有请求都会被引导到初始化页。
    """
    try:
        return get_db().execute("SELECT COUNT(*) FROM users WHERE is_admin=1").fetchone()[0] == 0
    except Exception:
        # 数据库尚未建好（如首次启动、迁移中）时，视为需要初始化。
        return True


@app.before_request
def load_user():
    # 首次初始化引导：没有管理员时，只放行 /setup 与静态资源。
    """请求钩子：加载当前用户、维护 CSRF 与在线状态。
    """
    if needs_setup() and request.path != "/setup" and not request.path.startswith("/static/"):
        return redirect(url_for("setup"))
    uid = session.get("uid")
    g.user = None
    if uid:
        g.user = get_db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if g.user is None:
            session.pop("uid", None)
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    if request.args.get("embed") == "1":
        session["client_embed"] = True
    client_port = request.args.get("client_port", type=int)
    if client_port and 0 < client_port < 65536:
        session["client_port"] = client_port
    if request.method == "POST" and not (
            (request.path.startswith("/api/yqzxwork/") or request.path.startswith("/api/yqzxhubwork/") or request.path.startswith("/api/client/"))):
        token = request.form.get("csrf") or request.headers.get("X-CSRF-Token")
        if token != session["csrf"]:
            abort(400, "CSRF 校验失败，请刷新页面重试。")
    # 权限开关：客户端 API / yqzxhubwork API 被管理员关闭时统一返回 503。
    try:
        if request.path.startswith("/api/client/") and not permission_enabled("client_api"):
            return jsonify(ok=False, error="管理员已关闭客户端 API。"), 503
        if (request.path.startswith("/api/yqzxwork/") or request.path.startswith("/api/yqzxhubwork/")) \
                and not permission_enabled("yqzxwork_api"):
            return jsonify(ok=False, error="管理员已关闭 yqzxhubwork API。"), 503
    except Exception:
        # 首次初始化或迁移中的容错：数据库不可用时跳过开关检查。
        pass
    _touch_presence()


@app.context_processor
def inject_globals():
    """模板上下文注入：向所有模板提供公共变量与辅助函数。
    """
    pending = 0
    active_notices = []
    admin_pending_games = 0
    admin_pending_developers = 0
    admin_pending_items = 0
    if g.user:
        pending = get_db().execute(
            "SELECT COUNT(*) FROM friend_requests WHERE to_id=? AND status='pending'",
            (g.user["id"],)).fetchone()[0]
        if g.user["is_admin"]:
            admin_pending_games = get_db().execute(
                "SELECT COUNT(*) FROM games WHERE status='pending'").fetchone()[0]
            admin_pending_developers = get_db().execute(
                "SELECT COUNT(*) FROM developers WHERE status='pending'").fetchone()[0]
            admin_pending_items = get_db().execute(
                "SELECT COUNT(*) FROM shop_items WHERE status='pending'").fetchone()[0]
        active_notices = get_db().execute(
            "SELECT n.* FROM notifications n LEFT JOIN notification_reads r "
            "ON r.notification_id=n.id AND r.user_id=? "
            "WHERE n.is_active=1 AND r.notification_id IS NULL ORDER BY n.id",
            (g.user["id"],)).fetchall()
    return dict(
        fmt_price=fmt_price,
        csrf_token=session.get("csrf", ""),
        cart_count=len(cart_ids()),
        nav_tags=[t for t, _ in CATEGORY_TILES],
        point_kinds=POINT_KINDS,
        owned=owned_ids(),
        wished=wish_ids(),
        in_cart=set(cart_ids()),
        chat=chat_snapshot(),
        friend_requests_pending=pending,
        admin_pending_games=admin_pending_games,
        admin_pending_developers=admin_pending_developers,
        admin_pending_items=admin_pending_items,
        point_kind_labels=KIND_LABELS,
        active_notices=active_notices,
        frame_of=frame_of,
        frame_css_key=frame_css_key,
        frame_hue=frame_hue,
        page_bg=user_page_bg(g.user),
        equipped_token=equipped_token,
        token_owns=lambda folder, iid: token_owns(get_db(), g.user["id"], folder, iid) if g.user else False,
        my_avatar=equipped_token(g.user, "tx") if g.user else None,
        my_profile_bg=equipped_token(g.user, "zybg") if g.user else None,
        my_emoticon=equipped_token(g.user, "bq") if g.user else None,
        my_frame_token=equipped_token(g.user, "txk") if g.user else None,
        theme_css=theme_css,
        permission_enabled=permission_enabled,
        active_home_sections=active_home_sections,
    )


@app.template_filter("playtime")
def playtime_filter(minutes):
    """模板过滤器：把分钟数格式化为可读的游戏时长。
    """
    if not minutes:
        return "0 小时"
    return "{:.1f} 小时".format(minutes / 60.0)


# ---------------------------------------------------------------- 静态美术
def _custom_art_file(gid, kind, n=0):
    """开发者上传的宣传图优先于自动封面。首页用 home，商店胶囊用 store，截图按序号。"""
    db = get_db()
    if kind == "shot":
        rows = db.execute(
            "SELECT stored_name FROM game_media WHERE game_id=? AND kind='shot' ORDER BY sort_order, id",
            (gid,)).fetchall()
        if n < 1 or n > len(rows):
            return None
        stored = rows[n - 1]["stored_name"]
    else:
        slot = ART_SLOT.get(kind)
        if not slot:
            return None
        row = db.execute(
            "SELECT stored_name FROM game_media WHERE game_id=? AND kind=? ORDER BY id DESC LIMIT 1",
            (gid, slot)).fetchone()
        if row is None:
            return None
        stored = row["stored_name"]
    if not stored or "/" in stored or "\\" in stored or ".." in stored:
        return None
    path = os.path.join(MEDIA_ROOT, str(gid), stored)
    if not os.path.isfile(path):
        return None
    return path, stored


def _media_response(path, stored):
    """直接返回字节。这版 Werkzeug 的 send_file 会把本地路径写进状态行。"""
    ext = os.path.splitext(stored)[1].lower()
    with open(path, "rb") as handle:
        data = handle.read()
    resp = Response(data, mimetype=MEDIA_TYPES.get(ext, "application/octet-stream"))
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Content-Length"] = str(len(data))
    return resp


def _svg_response(svg, cache=True):
    """把 SVG 字符串包装为带缓存头的响应。
    """
    resp = Response(svg, mimetype="image/svg+xml")
    resp.headers["Cache-Control"] = "public, max-age=86400" if cache else "no-cache"
    return resp


def _placeholder_art_svg():
    """未上传素材时的固定占位图（不再自动绘制游戏封面）。"""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 460 215" width="460" height="215">'
        '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="#16202d"/><stop offset="1" stop-color="#0e141b"/>'
        '</linearGradient></defs>'
        '<rect width="460" height="215" fill="url(#g)"/>'
        '<text x="230" y="118" text-anchor="middle" font-family="Microsoft YaHei,Arial" '
        'font-size="24" font-weight="700" fill="#3d5a75">YQZXHUB</text></svg>'
    )


def _placeholder_icon_svg():
    """生成默认应用图标的占位 SVG。
    """
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">'
        '<rect width="128" height="128" rx="18" fill="#16202d"/>'
        '<text x="64" y="82" text-anchor="middle" font-family="Microsoft YaHei,Arial" '
        'font-size="44" font-weight="700" fill="#66c0f4">YQ</text></svg>'
    )


def _letter_avatar_svg(user):
    """按用户名首字母生成字母头像 SVG。
    """
    hue = user["hue"]
    letter = xml_escape((user["nickname"] or "?")[0])
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 184 184" width="184" height="184">'
        '<defs><linearGradient id="a" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="hsl({h},70%,55%)"/>'
        '<stop offset="1" stop-color="hsl({h2},70%,28%)"/></linearGradient></defs>'
        '<rect width="184" height="184" fill="url(#a)"/>'
        '<text x="92" y="122" text-anchor="middle" font-family="Microsoft YaHei,Arial" font-size="96" '
        'font-weight="700" fill="#fff">{l}</text></svg>'
    ).format(h=hue, h2=(hue + 40) % 360, l=letter)


def _category_tile_svg(hue):
    """生成分类色块的占位 SVG。
    """
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 225 120" width="225" height="120">'
        '<defs><radialGradient id="c" cx=".3" cy=".3" r="1"><stop offset="0" stop-color="hsl({h},75%,45%)"/>'
        '<stop offset="1" stop-color="hsl({h},60%,12%)"/></radialGradient></defs>'
        '<rect width="225" height="120" fill="url(#c)"/></svg>'
    ).format(h=hue)


@app.route("/art/<int:gid>/<kind>.svg")
@app.route("/art/<int:gid>/<kind>/<int:n>.svg")
def game_art(gid, kind, n=0):
    """输出游戏宣传图：优先开发者上传素材，否则用占位图。
    """
    if kind not in ("header", "capsule", "main", "vertical", "shot", "tile", "library"):
        abort(404)
    custom = _custom_art_file(gid, kind, n)
    if custom:
        return _media_response(*custom)
    return _svg_response(_placeholder_art_svg())


@app.route("/icon/<int:gid>.svg")
def game_icon(gid):
    """游戏/软件图标：优先上传的 icon，否则固定占位图标。"""
    row = get_db().execute(
        "SELECT stored_name FROM game_media WHERE game_id=? AND kind='icon' ORDER BY id DESC LIMIT 1",
        (gid,)).fetchone()
    if row is not None:
        stored = row["stored_name"]
        if stored and "/" not in stored and "\\" not in stored and ".." not in stored:
            path = os.path.join(MEDIA_ROOT, str(gid), stored)
            if os.path.isfile(path):
                return _media_response(path, stored)
    return _svg_response(_placeholder_icon_svg())


def save_user_avatar(uid, avatar_file):
    """校验并保存上传头像（统一转 PNG，最长边 256px）。返回错误信息，成功返回 None。"""
    try:
        from PIL import Image
    except ImportError:
        return "服务器缺少图片组件（Pillow），暂时无法上传头像。"
    raw = avatar_file.read(AVATAR_MAX_BYTES + 1)
    if not raw:
        return "请选择一张图片。"
    if len(raw) > AVATAR_MAX_BYTES:
        return "头像图片不能超过 4 MB。"
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except (OSError, ValueError):
        return "无法识别这张图片，请使用 PNG / JPG / GIF / WEBP。"
    if img.width < 32 or img.height < 32:
        return "头像至少需要 32×32 像素。"
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA")
    img.thumbnail((AVATAR_SIZE, AVATAR_SIZE), Image.LANCZOS)
    name = "%d.png" % int(uid)
    try:
        os.makedirs(AVATAR_ROOT, exist_ok=True)
        img.save(os.path.join(AVATAR_ROOT, name), "PNG")
    except OSError:
        return "头像保存失败，请稍后重试。"
    db = get_db()
    db.execute("UPDATE users SET avatar=? WHERE id=?", (name, int(uid)))
    db.commit()
    return None


@app.route("/avatar/<int:uid>.svg")
def avatar(uid):
    """输出用户头像：优先上传头像，其次已装备的头像资源，最后字母头像。
    """
    user = get_db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if user is None:
        abort(404)
    name = user["avatar"] if "avatar" in user.keys() else ""
    if name:
        path = os.path.join(AVATAR_ROOT, os.path.basename(name))
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                data = fh.read()
            resp = Response(data, mimetype="image/png")
            resp.headers["Cache-Control"] = "no-cache"
            resp.headers["X-Content-Type-Options"] = "nosniff"
            return resp
    # 装备的点数商店头像（tx/setting.json）
    tx_item = equipped_token(user, "tx") if "equip_tx" in user.keys() else None
    if tx_item:
        tx_path = os.path.join(TOKEN_ROOT, "tx", tx_item["file"])
        if os.path.isfile(tx_path):
            with open(tx_path, "rb") as fh:
                data = fh.read()
            resp = Response(data, mimetype="image/png")
            resp.headers["Cache-Control"] = "no-cache"
            return resp
    return _svg_response(_letter_avatar_svg(user), cache=False)


@app.route("/art/tag/<int:hue>.svg")
def tag_art(hue):
    """按色相值生成标签配图 SVG。
    """
    return _svg_response(_category_tile_svg(hue % 360))


# ---------------------------------------------------------------- 商店首页
@app.route("/")
def index():
    """商店首页：展示推荐、新上架与点数商店精选。
    """
    has_games = get_db().execute("SELECT COUNT(*) FROM games").fetchone()[0] > 0
    featured = query_games("featured=1 AND coming_soon=0", order="sales DESC")
    specials = query_games("discount>0", order="discount DESC, sales DESC", limit=12)
    tag_sections = [(t, query_games("tags LIKE ? AND coming_soon=0", ("%" + t + "%",), limit=4))
                    for t in ("动作", "生存")]
    new_top = query_games("coming_soon=0", order="release_date DESC", limit=8)
    tabs = [
        ("new", "新品与热门商品", query_games("coming_soon=0", order="release_date DESC, sales DESC", limit=10)),
        ("top", "热销商品", query_games("coming_soon=0", order="sales DESC", limit=10)),
        ("soon", "即将推出", query_games("coming_soon=1", order="release_date ASC", limit=10)),
        ("specials", "优惠", query_games("discount>0", order="sales DESC", limit=10)),
        ("free", "全部免费", query_games("coming_soon=0", order="sales DESC", limit=10)),
    ]
    software = query_games("product_type='software' AND coming_soon=0", order="sales DESC", limit=8)
    # 点数商店首页精选：优先使用管理员在站点设置里指定的物品编号（code）。
    point_picks = []
    picks = get_json_setting("point_picks", [])
    if isinstance(picks, list) and picks:
        by_code = {it["code"]: it for it in load_shop_items()}
        for code in picks:
            it = by_code.get(code)
            if it:
                point_picks.append({
                    "id": it["id"], "name": it["name"], "kind": it["kind"],
                    "category": it.get("category") or "通用",
                    "cost": it["price"], "image_url": it["url"],
                })
    if not point_picks:
        # 管理员未指定时回退到默认：四类 token 资源 + 全站背景各取前几项。
        for folder in ("tx", "zybg", "bq", "txk"):
            for it in load_token_items(folder)[:2]:
                point_picks.append({
                    "id": it["id"], "name": it["name"], "kind": it["kind"],
                    "category": it.get("category") or "通用",
                    "cost": it["price"], "image_url": it["url"],
                })
        for bg in load_backgrounds()[:2]:
            point_picks.append({
                "id": bg["id"], "name": bg["name"], "kind": "background",
                "category": bg.get("category") or "通用",
                "cost": bg["price"], "image_url": bg["url"],
            })
        point_picks = point_picks[:4]
    promos = live_promotions()
    recommended = []
    if g.user:
        owned = owned_ids()
        if owned:
            tags = set()
            for gm in query_games("id IN ({})".format(",".join(str(i) for i in owned))):
                tags.update(gm["tags_list"])
            pool = [gm for gm in query_games("coming_soon=0") if gm["id"] not in owned]
            pool.sort(key=lambda gm: -len(tags.intersection(gm["tags_list"])))
            recommended = pool[:4]
    return render_template(
        "index.html", featured=featured, special_pages=chunks(specials, 4), tag_sections=tag_sections,
        new_pages=chunks(new_top, 4), tabs=tabs, software_pages=chunks(software, 4),
        category_pages=chunks(CATEGORY_TILES, 4), recommended=recommended, has_games=has_games,
        point_picks=point_picks, promos=promos,
    )


# ---------------------------------------------------------------- 游戏详情
@app.route("/app/<int:gid>")
@app.route("/app/<int:gid>/<slug>")
def game_page(gid, slug=None):
    """游戏详情页：展示介绍、评测、公告与购买入口。
    """
    gm = get_game(gid)
    if gm.get("status") != "approved":
        viewer = g.user
        if not (viewer and (viewer["id"] == gm.get("owner_id") or viewer["is_admin"])):
            abort(404)
    db = get_db()
    order = {"helpful": "r.helpful DESC", "recent": "r.created_at DESC"}.get(request.args.get("sort"), "r.helpful DESC")
    rfilter = request.args.get("filter", "all")
    where = "r.game_id=?"
    if rfilter == "positive":
        where += " AND r.recommended=1"
    elif rfilter == "negative":
        where += " AND r.recommended=0"
    reviews = db.execute(
        "SELECT r.*, u.nickname, u.id AS uid, u.frame, u.is_admin, l.playtime_min FROM reviews r "
        "JOIN users u ON u.id=r.user_id "
        "LEFT JOIN library l ON l.user_id=r.user_id AND l.game_id=r.game_id WHERE {} ORDER BY {} LIMIT 20".format(where, order),
        (gid,)).fetchall()
    recent = db.execute("SELECT SUM(recommended), COUNT(*) FROM reviews WHERE game_id=? AND created_at >= datetime('now','-30 days')",
                        (gid,)).fetchone()
    recent_summary = review_summary(recent[0] or 0, (recent[1] or 0) - (recent[0] or 0))
    my_review = None
    voted = set()
    if g.user:
        my_review = db.execute("SELECT * FROM reviews WHERE user_id=? AND game_id=?", (g.user["id"], gid)).fetchone()
        voted = {(r[0], r[1]) for r in db.execute("SELECT review_id, kind FROM review_votes WHERE user_id=?", (g.user["id"],))}
    similar = [x for x in query_games("id<>? AND coming_soon=0", (gid,)) if set(x["tags_list"]) & set(gm["tags_list"])]
    similar.sort(key=lambda x: -len(set(x["tags_list"]) & set(gm["tags_list"])))
    same_dev = query_games("developer=? AND id<>?", (gm["developer"], gid), limit=4)
    download_build = current_build_row(db, gid) if gm.get("status") == "approved" else None
    announcements = db.execute(
        "SELECT * FROM developer_announcements WHERE game_id=? AND is_published=1 ORDER BY id DESC LIMIT 5",
        (gid,)).fetchall()
    return render_template(
        "app.html", game=gm, announcements=announcements, reviews=reviews, my_review=my_review, voted=voted,
        recent_summary=recent_summary, recent_count=recent[1] or 0,
        min_req=json.loads(gm["min_req"]), rec_req=json.loads(gm["rec_req"]),
        similar=similar[:8], similar_pages=chunks(similar[:8], 4), same_dev=same_dev, rfilter=rfilter,
        rsort=request.args.get("sort", "helpful"), media=_media_bundle(gid),
        download_build=download_build,
    )


@app.route("/app/<int:gid>/review", methods=["POST"])
@login_required
def post_review(gid):
    """提交对某游戏的评测。
    """
    get_game(gid)
    if gid not in owned_ids():
        flash("只有拥有该游戏才能撰写评测。", "error")
        return redirect(url_for("game_page", gid=gid))
    body = (request.form.get("body") or "").strip()
    rec = 1 if request.form.get("recommended") == "1" else 0
    if len(body) < 5:
        flash("评测内容至少需要 5 个字。", "error")
        return redirect(url_for("game_page", gid=gid) + "#write_review")
    db = get_db()
    old = db.execute("SELECT recommended FROM reviews WHERE user_id=? AND game_id=?", (g.user["id"], gid)).fetchone()
    if old:
        db.execute("UPDATE reviews SET body=?, recommended=?, created_at=datetime('now','localtime') WHERE user_id=? AND game_id=?",
                   (body, rec, g.user["id"], gid))
        col_old = "positive" if old[0] else "negative"
        db.execute("UPDATE games SET {0}={0}-1 WHERE id=?".format(col_old), (gid,))
        flash("你的评测已更新。", "success")
    else:
        db.execute("INSERT INTO reviews (user_id, game_id, recommended, body) VALUES (?,?,?,?)",
                   (g.user["id"], gid, rec, body))
        rules = points_rules()
        add_points(db, g.user["id"], rules["review"], "发评论")
        add_exp(db, g.user["id"], rules["exp_review"], "发评论", community=True)
        flash("你的评测已发布，获得 {} 点。".format(rules["review"]), "success")
    db.execute("UPDATE games SET {0}={0}+1 WHERE id=?".format("positive" if rec else "negative"), (gid,))
    db.commit()
    return redirect(url_for("game_page", gid=gid) + "#reviews")


@app.route("/api/review/<int:rid>/vote", methods=["POST"])
@login_required
def vote_review(rid):
    """对评测投赞同或反对票。
    """
    kind = request.form.get("kind") or (request.get_json(silent=True) or {}).get("kind")
    if kind not in ("helpful", "funny"):
        abort(400)
    db = get_db()
    exists = db.execute("SELECT 1 FROM review_votes WHERE user_id=? AND review_id=? AND kind=?",
                        (g.user["id"], rid, kind)).fetchone()
    if exists:
        db.execute("DELETE FROM review_votes WHERE user_id=? AND review_id=? AND kind=?", (g.user["id"], rid, kind))
        db.execute("UPDATE reviews SET {0}=MAX({0}-1,0) WHERE id=?".format(kind), (rid,))
    else:
        db.execute("INSERT INTO review_votes VALUES (?,?,?)", (g.user["id"], rid, kind))
        db.execute("UPDATE reviews SET {0}={0}+1 WHERE id=?".format(kind), (rid,))
    db.commit()
    count = db.execute("SELECT {} FROM reviews WHERE id=?".format(kind), (rid,)).fetchone()[0]
    return jsonify(ok=True, active=not exists, count=count)


# ---------------------------------------------------------------- 搜索
@app.route("/search")
def search():
    """全站搜索：按关键词匹配游戏。
    """
    term = (request.args.get("term") or "").strip()
    tags = [t for t in request.args.getlist("tags") if t]
    specials = request.args.get("specials") == "1"
    hide_owned = request.args.get("hide_owned") == "1"
    kind = request.args.get("kind", "")
    if kind not in ("game", "software"):
        kind = ""
    sort = request.args.get("sort", "relevance")
    if sort not in SORTS:
        sort = "relevance"
    page = max(1, request.args.get("page", 1, type=int))

    where, params = ["1=1"], []
    if term:
        where.append("(name LIKE ? OR developer LIKE ? OR tags LIKE ?)")
        params += ["%" + term + "%"] * 3
    for t in tags:
        where.append("(',' || tags || ',') LIKE ?")
        params.append("%," + t + ",%")
    if specials:
        where.append("discount > 0")
    if kind:
        where.append("product_type = ?")
        params.append(kind)
    if hide_owned and g.user:
        where.append("id NOT IN (SELECT game_id FROM library WHERE user_id=?)")
        params.append(g.user["id"])
    where_sql = " AND ".join(where)
    total = get_db().execute("SELECT COUNT(*) FROM games WHERE " + where_sql, params).fetchone()[0]
    results = query_games(where_sql, params, order=SORTS[sort][1], limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE)
    all_tags = sorted({t for r in get_db().execute("SELECT tags FROM games") for t in r[0].split(",")})
    return render_template(
        "search.html", term=term, tags=tags, specials=specials, hide_owned=hide_owned, kind=kind,
        sort=sort, sorts=SORTS, results=results, total=total, page=page,
        pages=max(1, int(math.ceil(total / float(PAGE_SIZE)))), all_tags=all_tags,
    )


@app.route("/tag/<name>")
def tag_page(name):
    """标签页：展示某标签下的游戏。
    """
    return redirect(url_for("search", tags=name))


@app.route("/api/suggest")
def suggest():
    """搜索框自动补全建议接口。
    """
    term = (request.args.get("term") or "").strip()
    if not term:
        return jsonify([])
    rows = query_games("name LIKE ?", ("%" + term + "%",), limit=5)
    return jsonify([{"id": r["id"], "name": r["name"], "price": fmt_price(r["final_cents"]) if not r["coming_soon"] else "即将推出",
                     "url": url_for("game_page", gid=r["id"]), "img": url_for("game_art", gid=r["id"], kind="capsule")}
                    for r in rows])


# ---------------------------------------------------------------- 购物车 & 结账
@app.route("/cart")
def cart():
    """购物车页面。
    """
    ids = cart_ids()
    items = query_games("id IN ({})".format(",".join("?" * len(ids))), ids) if ids else []
    total = sum(i["final_cents"] for i in items)
    original = sum(i["price_cents"] for i in items)
    return render_template("cart.html", items=items, total=total, saved=original - total)


@app.route("/cart/add/<int:gid>", methods=["POST"])
def cart_add(gid):
    """把游戏加入购物车。
    """
    gm = get_game(gid)
    if gm["coming_soon"]:
        flash("该游戏尚未发售。", "error")
    elif gid in owned_ids():
        flash("《{}》已在你的库中。".format(gm["name"]), "info")
    else:
        return redirect(url_for("add_free", gid=gid), code=307)
    return back()


@app.route("/cart/remove/<int:gid>", methods=["POST"])
def cart_remove(gid):
    """从购物车移除游戏。
    """
    session["cart"] = [i for i in cart_ids() if i != gid]
    return redirect(url_for("cart"))


@app.route("/cart/clear", methods=["POST"])
def cart_clear():
    """清空购物车。
    """
    session["cart"] = []
    return redirect(url_for("cart"))


@app.route("/library/add_free/<int:gid>", methods=["POST"])
@login_required
def add_free(gid):
    """免费领取游戏并加入个人库。
    """
    gm = get_game(gid)
    if gm["coming_soon"]:
        abort(400)
    db = get_db()
    db.execute("INSERT OR IGNORE INTO library (user_id, game_id) VALUES (?,?)", (g.user["id"], gid))
    db.execute("UPDATE games SET sales=sales+1 WHERE id=?", (gid,))
    db.commit()
    flash("《{}》已添加到你的库。".format(gm["name"]), "success")
    return back()


@app.route("/checkout", methods=["GET", "POST"])
@login_required
def checkout():
    """结算：把购物车中的免费游戏加入库。
    """
    ids = [i for i in cart_ids() if i not in owned_ids()]
    items = query_games("id IN ({})".format(",".join("?" * len(ids))), ids) if ids else []
    total = sum(i["final_cents"] for i in items)
    if not items:
        session["cart"] = []
        flash("购物车是空的。", "info")
        return redirect(url_for("cart"))
    if request.method == "POST":
        if not request.form.get("agree"):
            flash("请先同意用户协议。", "error")
            return redirect(url_for("checkout"))
        db = get_db()
        wallet = db.execute("SELECT wallet_cents FROM users WHERE id=?", (g.user["id"],)).fetchone()[0]
        if wallet < total:
            flash("点数不足。可到点数账户每日签到获取 100 点。", "error")
            return redirect(url_for("checkout"))
        add_points(db, g.user["id"], -total, "购买游戏")
        for it in items:
            db.execute("INSERT OR IGNORE INTO library (user_id, game_id) VALUES (?,?)", (g.user["id"], it["id"]))
            db.execute("DELETE FROM wishlist WHERE user_id=? AND game_id=?", (g.user["id"], it["id"]))
            db.execute("UPDATE games SET sales=sales+1 WHERE id=?", (it["id"],))
        cur = db.execute("INSERT INTO orders (user_id, total_cents, items) VALUES (?,?,?)",
                         (g.user["id"], total, json.dumps([i["id"] for i in items])))
        db.commit()
        session["cart"] = []
        return render_template("receipt.html", items=items, total=total, order_id=cur.lastrowid)
    return render_template("checkout.html", items=items, total=total)


# ---------------------------------------------------------------- 点数
def _claimed_today(db, uid):
    """判断用户今天是否已签到领取点数。
    """
    row = db.execute(
        "SELECT 1 FROM point_log WHERE user_id=? AND reason='每日签到' AND substr(created_at,1,10)=date('now','localtime')",
        (uid,)).fetchone()
    return row is not None


@app.route("/points")
@app.route("/wallet")
@login_required
def wallet():
    """点数账户页：展示余额、签到与流水。
    """
    db = get_db()
    orders = db.execute("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC", (g.user["id"],)).fetchall()
    names = {r["id"]: r["name"] for r in db.execute("SELECT id, name FROM games")}
    history = [dict(o, names=[names.get(i, "?") for i in json.loads(o["items"])]) for o in orders]
    log = db.execute("SELECT * FROM point_log WHERE user_id=? ORDER BY id DESC LIMIT 20", (g.user["id"],)).fetchall()
    # 已拥有的装饰：四类 token 资源 + 全站背景 + 历史 point_items（若有）
    owned_items = []
    for folder in TOKEN_FOLDERS:
        by_id = {it["id"]: it for it in load_token_items(folder)}
        for r in db.execute(
                "SELECT item_id FROM token_owns WHERE user_id=? AND folder=? ORDER BY acquired_at DESC",
                (g.user["id"], folder)):
            it = by_id.get(r[0])
            if it:
                owned_items.append({
                    "name": it["name"], "kind": it["kind"], "image_url": it["url"],
                })
    bg_map = {b["id"]: b for b in load_backgrounds()}
    for r in db.execute("SELECT bg_id FROM background_owns WHERE user_id=? ORDER BY acquired_at DESC",
                        (g.user["id"],)):
        bg = bg_map.get(r[0])
        if bg:
            owned_items.append({"name": bg["name"], "kind": "background", "image_url": bg["url"]})
    for r in db.execute(
            "SELECT i.name, i.kind, i.hue FROM point_inventory inv JOIN point_items i ON i.id=inv.item_id "
            "WHERE inv.user_id=? ORDER BY inv.acquired_at DESC", (g.user["id"],)):
        owned_items.append({"name": r["name"], "kind": r["kind"], "image_url": ""})
    lvl, prog, lvl_color = level_info(g.user)
    return render_template("wallet.html", history=history, log=log, owned_items=owned_items,
                           claimed_today=_claimed_today(db, g.user["id"]),
                           rules=points_rules(), exp=int(g.user["exp"] if "exp" in g.user.keys() else 0),
                           level=lvl, level_progress=prog, level_color=lvl_color,
                           streak=int(g.user["signin_streak"] if "signin_streak" in g.user.keys() else 0))


@app.route("/points/claim", methods=["POST"])
@login_required
def claim_points():
    """处理请求 /points/claim：签到奖励点数与经验，连续签到有额外奖励。"""
    db = get_db()
    if _claimed_today(db, g.user["id"]):
        flash("今天已经签到过了。", "info")
    else:
        rules = points_rules()
        today = date.today()
        streak = _apply_signin(db, g.user["id"], rules)
        msg = "签到成功，获得 {} 点、{} 经验。".format(rules["signin"], rules["exp_signin"])
        if streak > 1:
            msg += " 连续签到 {} 天，额外获得 {} 点、{} 经验！".format(
                streak, rules["signin_streak"], rules["exp_signin_streak"])
        db.commit()
        flash(msg, "success")
    return redirect(url_for("wallet"))


def _apply_signin(db, uid, rules):
    """执行签到：写入签到流水，按连签天数发放点数与经验，返回连签天数。"""
    today = date.today()
    user = db.execute("SELECT last_signin_date, signin_streak FROM users WHERE id=?", (uid,)).fetchone()
    last = user["last_signin_date"] if user else ""
    streak = 1
    if last:
        try:
            gap = (today - date.fromisoformat(last)).days
        except ValueError:
            gap = 99
        if gap == 1:
            streak = int(user["signin_streak"] or 0) + 1
        elif gap > 1:
            streak = 1
    add_points(db, uid, rules["signin"], "每日签到")
    add_exp(db, uid, rules["exp_signin"], "每日签到")
    if streak > 1:
        add_points(db, uid, rules["signin_streak"], "连续签到奖励")
        add_exp(db, uid, rules["exp_signin_streak"], "连续签到奖励")
    db.execute("UPDATE users SET last_signin_date=?, signin_streak=? WHERE id=?",
               (today.isoformat(), streak, uid))
    return streak


@app.route("/points/shop")
def points_shop():
    """点数商店：按游戏/系列分类展示（不再按物品类型分栏）。"""
    category = request.args.get("category") or ""
    categories = shop_categories()
    if category and category not in categories:
        category = ""
    kind = request.args.get("kind") or ""
    if kind not in KIND_LABELS:
        kind = ""
    items = load_shop_items(category=category or None, kind=kind or None)
    uid = g.user["id"] if g.user else 0
    owned_tokens = set()
    owned_bgs = set()
    if g.user:
        owned_tokens = {(r[0], r[1]) for r in get_db().execute(
            "SELECT folder, item_id FROM token_owns WHERE user_id=?", (uid,))}
        owned_bgs = {r[0] for r in get_db().execute(
            "SELECT bg_id FROM background_owns WHERE user_id=?", (uid,))}
    for it in items:
        kind = it["kind"]
        folder = it["folder"]
        if kind == "background":
            it["owned"] = it["id"] in owned_bgs
            it["equipped"] = (g.user["background"] or "") == it["id"] if g.user else False
        else:
            it["owned"] = (folder, it["id"]) in owned_tokens
            field = TOKEN_FOLDERS[folder][1] if folder in TOKEN_FOLDERS else ""
            equipped_id = (g.user[field] if field in g.user.keys() else "") if g.user else ""
            it["equipped"] = it["id"] == equipped_id
        it["free"] = it["price"] <= 0
    # 按游戏/系列分类分组：每个分类一整排（模板中横向滑动卡片）。
    groups = []
    group_map = {}
    for it in items:
        c = it.get("category") or "通用"
        if c not in group_map:
            group_map[c] = {"category": c, "items": []}
            groups.append(group_map[c])
        group_map[c]["items"].append(it)
    # 管理员指定的顶部推荐（按 code 顺序）。
    featured_codes = get_json_setting("shop_featured", [])
    featured = []
    if isinstance(featured_codes, list) and featured_codes and not category:
        by_code = {it["code"]: it for it in items}
        for code in featured_codes:
            if code in by_code:
                featured.append(by_code[code])
    return render_template("points_shop.html", category=category, categories=categories,
                           kind=kind, kind_labels=KIND_LABELS,
                           items=items, groups=groups, featured=featured,
                           owned_tokens=owned_tokens, owned_backgrounds=owned_bgs)


@app.route("/points/background/<bg_id>/redeem", methods=["POST"])
@login_required
def redeem_background(bg_id):
    """兑换全站背景。
    """
    bg = background_by_id(bg_id)
    if bg is None:
        abort(404)
    db = get_db()
    uid = g.user["id"]
    owned = db.execute("SELECT 1 FROM background_owns WHERE user_id=? AND bg_id=?", (uid, bg["id"])).fetchone()
    if owned is None:
        price = bg["price"]
        balance = db.execute("SELECT wallet_cents FROM users WHERE id=?", (uid,)).fetchone()[0]
        if balance < price:
            flash("点数不足，还差 {} 点。".format(price - balance), "error")
            return _category_redirect(bg)
        if price > 0:
            add_points(db, uid, -price, "兑换背景 " + bg["name"])
        db.execute("INSERT OR IGNORE INTO background_owns (user_id, bg_id) VALUES (?,?)", (uid, bg["id"]))
        db.execute("UPDATE users SET background=? WHERE id=?", (bg["id"], uid))
        db.commit()
        flash("已{}「{}」并设为全站背景。".format("兑换" if price > 0 else "领取", bg["name"]), "success")
    else:
        db.execute("UPDATE users SET background=? WHERE id=?", (bg["id"], uid))
        db.commit()
        flash("已把「{}」设为你的全站背景。".format(bg["name"]), "success")
    return _category_redirect(bg)


@app.route("/profile/background/<bg_id>/equip", methods=["POST"])
@login_required
def equip_background(bg_id):
    """装备已拥有的全站背景。
    """
    bg = background_by_id(bg_id)
    if bg is None:
        abort(404)
    db = get_db()
    uid = g.user["id"]
    owns = db.execute("SELECT 1 FROM background_owns WHERE user_id=? AND bg_id=?", (uid, bg["id"])).fetchone()
    if owns is None and bg["price"] > 0:
        flash("还没有拥有这个背景，先去点数商店兑换。", "error")
        return _category_redirect(bg)
    if owns is None:
        db.execute("INSERT OR IGNORE INTO background_owns (user_id, bg_id) VALUES (?,?)", (uid, bg["id"]))
    db.execute("UPDATE users SET background=? WHERE id=?", (bg["id"], uid))
    db.commit()
    flash("全站背景已更新为「{}」。".format(bg["name"]), "success")
    return redirect(url_for("profile", username=g.user["username"]))


@app.route("/profile/background/clear", methods=["POST"])
@login_required
def clear_background():
    """恢复默认全站背景。
    """
    db = get_db()
    db.execute("UPDATE users SET background='' WHERE id=?", (g.user["id"],))
    db.commit()
    flash("已恢复默认页面背景。", "success")
    return redirect(url_for("profile", username=g.user["username"]))


# ---------------- 四类 token 资源：兑换 / 装备 / 取消装备 ----------------
def _category_redirect(item):
    """装备操作后回到商店对应游戏/系列分类。"""
    return redirect(url_for("points_shop", category=item.get("category") or ""))


def _token_redirect(folder, item=None):
    """装备操作后回到商店对应分类（优先物品所属游戏/系列）。"""
    if item is not None:
        return _category_redirect(item)
    return redirect(url_for("points_shop"))


@app.route("/points/token/<folder>/<item_id>/redeem", methods=["POST"])
@login_required
def redeem_token(folder, item_id):
    """兑换四类资源（头像/主页背景/表情/头像框）；price=0 免费领取。"""
    if folder not in TOKEN_FOLDERS:
        abort(404)
    item = token_item_by_id(folder, item_id)
    if item is None:
        abort(404)
    db = get_db()
    uid = g.user["id"]
    if not token_owns(db, uid, folder, item_id):
        price = item["price"]
        if price > 0:
            balance = db.execute("SELECT wallet_cents FROM users WHERE id=?", (uid,)).fetchone()[0]
            if balance < price:
                flash("点数不足，还差 {} 点。".format(price - balance), "error")
                return _token_redirect(folder, item)
            add_points(db, uid, -price, "兑换{} {}".format(item["kind_label"], item["name"]))
        db.execute(
            "INSERT OR IGNORE INTO token_owns (user_id, folder, item_id) VALUES (?,?,?)",
            (uid, folder, item_id))
        db.commit()
        flash("已{}「{}」。".format("兑换" if price > 0 else "领取", item["name"]), "success")
    # 兑换后自动装备
    field = TOKEN_FOLDERS[folder][1]
    db.execute("UPDATE users SET {}=? WHERE id=?".format(field), (item_id, uid))
    db.commit()
    return _token_redirect(folder, item)


@app.route("/points/token/<folder>/<item_id>/equip", methods=["POST"])
@login_required
def equip_token(folder, item_id):
    """装备已拥有的装饰资源。
    """
    if folder not in TOKEN_FOLDERS:
        abort(404)
    item = token_item_by_id(folder, item_id)
    if item is None:
        abort(404)
    db = get_db()
    uid = g.user["id"]
    if not token_owns(db, uid, folder, item_id) and item["price"] > 0:
        flash("还没有拥有「{}」，先去点数商店兑换。".format(item["name"]), "error")
        return _token_redirect(folder, item)
    if not token_owns(db, uid, folder, item_id):
        db.execute(
            "INSERT OR IGNORE INTO token_owns (user_id, folder, item_id) VALUES (?,?,?)",
            (uid, folder, item_id))
    field = TOKEN_FOLDERS[folder][1]
    db.execute("UPDATE users SET {}=? WHERE id=?".format(field), (item_id, uid))
    db.commit()
    flash("已装备「{}」。".format(item["name"]), "success")
    return _token_redirect(folder, item)


@app.route("/points/token/<folder>/clear", methods=["POST"])
@login_required
def clear_token(folder):
    """恢复某类装饰资源的默认状态。
    """
    if folder not in TOKEN_FOLDERS:
        abort(404)
    field = TOKEN_FOLDERS[folder][1]
    db = get_db()
    db.execute("UPDATE users SET {}='' WHERE id=?".format(field), (g.user["id"],))
    db.commit()
    flash("已恢复默认{}。".format(TOKEN_FOLDERS[folder][0]), "success")
    return _token_redirect(folder)


# ---------------------------------------------------------------- 设置：开发者/管理员添加点数商店物品 + 审核
SHOP_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
SHOP_IMAGE_MAX = 4 * 1024 * 1024
SUBMITTABLE_KINDS = {
    "background": "bg", "avatar": "tx", "profile_bg": "zybg",
    "emoticon": "bq", "frame": "txk",
}


def _shop_item_categories():
    """可选分类：已有游戏名 + 已上架分类 + 已提交分类，去重。"""
    db = get_db()
    cats = []
    for r in db.execute("SELECT name FROM games ORDER BY name"):
        if r[0] and r[0] not in cats:
            cats.append(r[0])
    for r in db.execute("SELECT DISTINCT category FROM shop_items WHERE category!='' ORDER BY category"):
        if r[0] and r[0] not in cats:
            cats.append(r[0])
    for c in ("通用",):
        if c not in cats:
            cats.append(c)
    return cats


def _save_shop_image(storage, code):
    """保存点数物品图片到 static/images/shop_items，返回 image_url 或 None。"""
    if storage is None or not storage.filename:
        return None
    ext = os.path.splitext(storage.filename)[1].lower()
    if ext not in SHOP_IMAGE_EXTS:
        return None
    data = storage.read(SHOP_IMAGE_MAX + 1)
    if not data or len(data) > SHOP_IMAGE_MAX:
        return None
    os.makedirs(SHOP_ITEM_ROOT, exist_ok=True)
    stored = "{}_{}{}".format(re.sub(r"[^A-Za-z0-9_-]", "", code) or "item",
                              secrets.token_hex(6), ext)
    path = os.path.join(SHOP_ITEM_ROOT, stored)
    try:
        with open(path, "wb") as fh:
            fh.write(data)
    except OSError:
        return None
    return "images/shop_items/" + stored


@app.route("/partner/shop-items", methods=["GET", "POST"])
@login_required
def partner_shop_items():
    """开发者门户 - 设置：提交点数商店物品。开发者提交需管理员审核。"""
    db = get_db()
    uid = g.user["id"]
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        description = (request.form.get("description") or "").strip()
        category = (request.form.get("category") or "").strip() or "通用"
        kind = (request.form.get("kind") or "").strip()
        price = request.form.get("price", type=int)
        price = max(0, price if price is not None else 0)
        storage = request.files.get("image")
        if not name:
            flash("请填写物品名称。", "error")
        elif kind not in SUBMITTABLE_KINDS:
            flash("请选择物品类型。", "error")
        elif storage is None or not storage.filename:
            flash("请上传物品图片。", "error")
        else:
            code = "si_" + secrets.token_hex(6)
            image_url = _save_shop_image(storage, code)
            if not image_url:
                flash("图片上传失败：仅支持 PNG/JPG/WEBP/GIF，且不超过 4MB。", "error")
            else:
                status = "approved" if g.user["is_admin"] else "pending"
                db.execute(
                    "INSERT INTO shop_items (code,name,description,kind,category,image_url,price,status,submitter_id) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (code, name[:80], description[:500], kind, category[:60], image_url, price,
                     status, uid))
                db.commit()
                if status == "approved":
                    flash("物品「{}」已直接上架。".format(name), "success")
                else:
                    flash("物品「{}」已提交，等待管理员审核。".format(name), "success")
                return redirect(url_for("partner_shop_items"))
    rows = db.execute(
        "SELECT * FROM shop_items WHERE submitter_id=? ORDER BY id DESC", (uid,)).fetchall()
    items = [_shop_item_view(r) for r in rows]
    return render_template("partner/shop_items.html", items=items,
                           categories=_shop_item_categories(),
                           kind_options=SUBMITTABLE_KINDS)


@app.route("/partner/shop-items/<int:iid>/delete", methods=["POST"])
@login_required
def partner_shop_item_delete(iid):
    """处理请求 /partner/shop-items/<int:iid>/delete。
    """
    db = get_db()
    row = db.execute("SELECT * FROM shop_items WHERE id=? AND submitter_id=?",
                     (iid, g.user["id"])).fetchone()
    if row is None:
        abort(404)
    if row["status"] == "approved" and not g.user["is_admin"]:
        flash("已上架物品不能自行删除，请联系管理员。", "error")
        return redirect(url_for("partner_shop_items"))
    _remove_shop_image(row["image_url"])
    db.execute("DELETE FROM shop_items WHERE id=?", (iid,))
    db.commit()
    flash("物品「{}」已删除。".format(row["name"]), "success")
    return redirect(url_for("partner_shop_items"))


def _remove_shop_image(image_url):
    """删除 shop_items 上传的图片（不删 token 文件夹里的内置图）。"""
    if not image_url or not image_url.startswith("images/shop_items/"):
        return
    path = os.path.join(BASE_DIR, "static", image_url)
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


@app.route("/admin/shop-items", methods=["GET", "POST"])
@login_required
def admin_shop_items():
    """管理控制台 - 点数商店：审核开发者提交的物品，也可直接添加。"""
    if not g.user["is_admin"]:
        abort(403)
    db = get_db()
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        description = (request.form.get("description") or "").strip()
        category = (request.form.get("category") or "").strip() or "通用"
        kind = (request.form.get("kind") or "").strip()
        price = request.form.get("price", type=int)
        price = max(0, price if price is not None else 0)
        storage = request.files.get("image")
        if not name or kind not in SUBMITTABLE_KINDS or storage is None or not storage.filename:
            flash("请填写名称、类型并上传图片。", "error")
        else:
            code = "si_" + secrets.token_hex(6)
            image_url = _save_shop_image(storage, code)
            if not image_url:
                flash("图片上传失败：仅支持 PNG/JPG/WEBP/GIF，且不超过 4MB。", "error")
            else:
                db.execute(
                    "INSERT INTO shop_items (code,name,description,kind,category,image_url,price,status,submitter_id,reviewed_at) "
                    "VALUES (?,?,?,?,?,?,?, 'approved', NULL, datetime('now','localtime'))",
                    (code, name[:80], description[:500], kind, category[:60], image_url, price))
                db.commit()
                flash("物品「{}」已直接上架。".format(name), "success")
                return redirect(url_for("admin_shop_items"))
    status_filter = request.args.get("status") or ""
    where, params = "1=1", []
    if status_filter in ("pending", "approved", "rejected"):
        where += " AND status=?"
        params.append(status_filter)
    rows = db.execute(
        "SELECT s.*, u.nickname AS submitter_name FROM shop_items s "
        "LEFT JOIN users u ON u.id=s.submitter_id WHERE {} ORDER BY "
        "CASE status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END, s.id DESC".format(where),
        params).fetchall()
    items = []
    for r in rows:
        d = _shop_item_view(r)
        d["submitter_name"] = r["submitter_name"] or "管理员"
        items.append(d)
    pending_count = db.execute("SELECT COUNT(*) FROM shop_items WHERE status='pending'").fetchone()[0]
    return render_template("admin/shop_items.html", items=items,
                           categories=_shop_item_categories(),
                           kind_options=SUBMITTABLE_KINDS,
                           status_filter=status_filter, pending_count=pending_count)


@app.route("/admin/shop-items/<int:iid>/<action>", methods=["POST"])
@login_required
def admin_shop_item_action(iid, action):
    """处理请求 /admin/shop-items/<int:iid>/<action>。
    """
    if not g.user["is_admin"]:
        abort(403)
    db = get_db()
    row = db.execute("SELECT * FROM shop_items WHERE id=?", (iid,)).fetchone()
    if row is None:
        abort(404)
    if action == "approve":
        db.execute("UPDATE shop_items SET status='approved', review_note='', reviewed_at=datetime('now','localtime') WHERE id=?", (iid,))
        flash("物品「{}」已通过审核并上架。".format(row["name"]), "success")
    elif action == "reject":
        note = (request.form.get("review_note") or "").strip()[:200]
        db.execute("UPDATE shop_items SET status='rejected', review_note=?, reviewed_at=datetime('now','localtime') WHERE id=?",
                   (note, iid))
        flash("物品「{}」已拒绝。".format(row["name"]), "info")
    elif action == "delete":
        _remove_shop_image(row["image_url"])
        db.execute("DELETE FROM shop_items WHERE id=?", (iid,))
        flash("物品「{}」已删除。".format(row["name"]), "success")
    else:
        abort(404)
    db.commit()
    return redirect(url_for("admin_shop_items"))


@app.route("/profile/frame", methods=["POST"])
@login_required
def set_frame():
    """处理请求 /profile/frame。
    """
    choice = (request.form.get("frame") or "").strip()
    db = get_db()
    uid = g.user["id"]
    if choice in ("", "none"):
        value = choice
    elif choice == "admin":
        if not g.user["is_admin"]:
            flash("管理员头像框只对管理员开放。", "error")
            return redirect(url_for("profile", username=g.user["username"]))
        value = "admin"
    elif choice == "developer":
        if not is_developer(uid):
            flash("开发者头像框只对开发者开放。", "error")
            return redirect(url_for("profile", username=g.user["username"]))
        value = "developer"
    elif choice.startswith("item:"):
        iid = choice.split(":", 1)[1]
        if not (iid.isdigit() and db.execute(
                "SELECT 1 FROM point_inventory inv JOIN point_items i ON i.id=inv.item_id "
                "WHERE inv.user_id=? AND inv.item_id=? AND i.kind='frame'",
                (uid, int(iid))).fetchone()):
            flash("还没有拥有这个头像边框。", "error")
            return redirect(url_for("profile", username=g.user["username"]))
        value = "item:" + iid
    else:
        value = ""
    db.execute("UPDATE users SET frame=? WHERE id=?", (value, uid))
    db.commit()
    flash("头像框设置已保存。", "success")
    return redirect(url_for("profile", username=g.user["username"]))


@app.route("/points/shop/<int:iid>/redeem", methods=["POST"])
@login_required
def redeem_point_item(iid):
    """处理请求 /points/shop/<int:iid>/redeem。
    """
    db = get_db()
    item = db.execute("SELECT * FROM point_items WHERE id=?", (iid,)).fetchone()
    if item is None:
        abort(404)
    if db.execute("SELECT 1 FROM point_inventory WHERE user_id=? AND item_id=?", (g.user["id"], iid)).fetchone():
        flash("「{}」已经在你的库存里。".format(item["name"]), "info")
        return redirect(url_for("points_shop", kind=item["kind"]))
    balance = db.execute("SELECT wallet_cents FROM users WHERE id=?", (g.user["id"],)).fetchone()[0]
    if balance < item["cost"]:
        flash("点数不足，还差 {} 点。".format(item["cost"] - balance), "error")
        return redirect(url_for("points_shop", kind=item["kind"]))
    add_points(db, g.user["id"], -item["cost"], "兑换 " + item["name"])
    db.execute("INSERT INTO point_inventory (user_id, item_id) VALUES (?,?)", (g.user["id"], iid))
    db.commit()
    flash("已兑换「{}」。".format(item["name"]), "success")
    return redirect(url_for("points_shop", kind=item["kind"]))


# ---------------------------------------------------------------- 愿望单
@app.route("/wishlist")
@app.route("/wishlist/<username>")
def wishlist(username=None):
    """处理请求 /wishlist。
    """
    db = get_db()
    if username is None:
        if g.user is None:
            return redirect(url_for("login", next=request.path))
        owner = g.user
    else:
        owner = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if owner is None:
            abort(404)
    order = {"price": "final_cents ASC", "discount": "discount DESC", "name": "name ASC"}.get(
        request.args.get("sort"), "w.added_at DESC")
    rows = db.execute(
        "SELECT g.*, (g.price_cents * (100 - g.discount) / 100) AS final_cents, w.added_at FROM wishlist w "
        "JOIN games g ON g.id=w.game_id WHERE w.user_id=? ORDER BY {}".format(order), (owner["id"],)).fetchall()
    items = []
    for r in rows:
        gm = game_view(r)
        gm["added_at"] = r["added_at"][:10]
        items.append(gm)
    return render_template("wishlist.html", owner=owner, items=items, sort=request.args.get("sort", "added"))


@app.route("/api/wishlist/<int:gid>", methods=["POST"])
@login_required
def toggle_wishlist(gid):
    """处理请求 /api/wishlist/<int:gid>。
    """
    gm = get_game(gid)
    db = get_db()
    if gid in wish_ids():
        db.execute("DELETE FROM wishlist WHERE user_id=? AND game_id=?", (g.user["id"], gid))
        active = False
    else:
        db.execute("INSERT INTO wishlist (user_id, game_id) VALUES (?,?)", (g.user["id"], gid))
        active = True
    db.commit()
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify(ok=True, active=active, name=gm["name"])
    return back()


# ---------------------------------------------------------------- 游戏库
@app.route("/library")
@login_required
def library():
    """处理请求 /library。
    """
    db = get_db()
    sort = request.args.get("sort", "recent")
    order = {
        "recent": "(l.last_played IS NULL) ASC, l.last_played DESC",
        "name": "g.name COLLATE NOCASE ASC",
        "hours": "l.playtime_min DESC",
    }.get(sort, "g.name")
    rows = db.execute(
        "SELECT g.*, (g.price_cents * (100 - g.discount) / 100) AS final_cents, l.playtime_min, l.last_played, l.installed, l.purchased_at "
        "FROM library l JOIN games g ON g.id=l.game_id WHERE l.user_id=? ORDER BY " + order, (g.user["id"],)).fetchall()
    games = []
    for r in rows:
        gm = game_view(r)
        gm.update(playtime_min=r["playtime_min"], last_played=r["last_played"], installed=r["installed"],
                  purchased_at=r["purchased_at"])
        games.append(gm)
    build_ids = {r["game_id"]: r["id"] for r in db.execute(
        "SELECT b.game_id, b.id FROM builds b JOIN games g ON g.id=b.game_id "
        "WHERE b.id = COALESCE("
        "(SELECT b1.id FROM builds b1 WHERE b1.id=g.current_build_id AND b1.stored_name!=''), "
        "(SELECT MAX(b2.id) FROM builds b2 WHERE b2.game_id=g.id AND b2.branch='default' "
        "AND b2.status='published' AND b2.stored_name!='')) "
        "AND b.stored_name!=''")}
    for gm in games:
        gm["build_id"] = build_ids.get(gm["id"])
    q = (request.args.get("q") or "").strip()
    if q:
        games = [x for x in games if q.lower() in x["name"].lower()]
    sel_id = request.args.get("game", type=int)
    selected = next((x for x in games if x["id"] == sel_id), None)
    recent = sorted([x for x in games if x["last_played"]], key=lambda x: x["last_played"], reverse=True)[:8]
    return render_template("library.html", games=games, selected=selected, recent=recent, q=q, sort=sort)


@app.route("/library/<int:gid>/<action>", methods=["POST"])
@login_required
def library_action(gid, action):
    """处理请求 /library/<int:gid>/<action>。
    """
    db = get_db()
    row = db.execute("SELECT * FROM library WHERE user_id=? AND game_id=?", (g.user["id"], gid)).fetchone()
    if row is None:
        abort(404)
    if action == "install":
        db.execute("UPDATE library SET installed=1 WHERE user_id=? AND game_id=?", (g.user["id"], gid))
        flash("安装完成（模拟）。", "success")
    elif action == "uninstall":
        db.execute("UPDATE library SET installed=0 WHERE user_id=? AND game_id=?", (g.user["id"], gid))
        flash("已卸载。", "info")
    elif action == "play":
        if not row["installed"]:
            abort(400)
        db.execute("UPDATE library SET playtime_min=playtime_min+30, last_played=datetime('now','localtime') "
                   "WHERE user_id=? AND game_id=?", (g.user["id"], gid))
        flash("你玩了 30 分钟（模拟游戏时间已记录）。", "success")
    else:
        abort(404)
    db.commit()
    return redirect(url_for("library", game=gid))


def _touch_presence():
    """内部辅助函数：touch presence。
    """
    if not g.user or request.endpoint in ("static", "game_art", "avatar", "tag_art", "serve_media"):
        return
    seen = g.user["last_seen"] if "last_seen" in g.user.keys() else None
    now = datetime.now()
    if seen:
        try:
            if (now - datetime.strptime(seen, "%Y-%m-%d %H:%M:%S")).total_seconds() < 60:
                return
        except ValueError:
            pass
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    get_db().execute("UPDATE users SET last_seen=? WHERE id=?", (stamp, g.user["id"]))
    get_db().commit()


def _is_online(last_seen):
    """内部辅助函数：is online。
    """
    if not last_seen:
        return False
    try:
        seen = datetime.strptime(last_seen, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return datetime.now() - seen < timedelta(minutes=10)


def _rel_time_text(stamp):
    """把时间戳转成「刚刚 / N 分钟前 / N 小时前 / N 天前」。"""
    try:
        seen = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return ""
    secs = int((datetime.now() - seen).total_seconds())
    if secs < 0:
        secs = 0
    if secs < 60:
        return "刚刚"
    if secs < 3600:
        return "%d 分钟前" % (secs // 60)
    if secs < 86400:
        return "%d 小时前" % (secs // 3600)
    return "%d 天前" % (secs // 86400)


def _presence_status(user_row, presence=None):
    """好友状态：游戏中 / 在线 / 离线。结合网页在线与客户端上报。"""
    uid = user_row["id"]
    if presence is None:
        presence = get_db().execute(
            "SELECT * FROM client_presence WHERE user_id=?", (uid,)).fetchone()
    keys = user_row.keys()
    web_online = _is_online(user_row["last_seen"]) if "last_seen" in keys else False
    client_online = bool(presence and _is_online(presence["last_seen"]))
    playing = bool(presence and client_online and (presence["game_name"] or ""))
    if playing:
        text = "正在玩 " + presence["game_name"]
    elif web_online or client_online:
        text = "在线"
    elif "last_seen" in keys and user_row["last_seen"]:
        text = "离线 · 最后在线 " + _rel_time_text(user_row["last_seen"])
    else:
        text = "离线"
    return {"playing": playing, "online": web_online or client_online, "status_text": text}


def _frame_payload(user):
    """好友头像框数据，供 JS 重建聊天顶部头像。"""
    f = frame_of(user)
    css = frame_css_key(f)
    color = ""
    if css == "item":
        hue = frame_hue(user)
        if hue is not None:
            color = "hsl(%d,85%%,62%%)" % hue
    return {"frame_css": css, "frame_color": color}


def chat_snapshot():
    """Chat snapshot。
    """
    if not g.user:
        return {"friends": [], "unread": 0, "groups": []}
    uid = g.user["id"]
    rows = get_db().execute(
        "SELECT u.*, "
        "(SELECT body FROM messages m WHERE ((m.sender_id=u.id AND m.recipient_id=?) OR (m.sender_id=? AND m.recipient_id=u.id)) "
        "ORDER BY m.id DESC LIMIT 1) AS last_body, "
        "(SELECT COUNT(*) FROM messages m WHERE m.sender_id=u.id AND m.recipient_id=? AND m.read_at IS NULL) AS unread "
        "FROM friends f JOIN users u ON u.id=f.friend_id WHERE f.user_id=? ORDER BY unread DESC, u.nickname",
        (uid, uid, uid, uid)).fetchall()
    friends = []
    unread = 0
    for row in rows:
        status = _presence_status(row)
        item = {
            "id": row["id"], "username": row["username"], "nickname": row["nickname"],
            "online": status["online"], "playing": status["playing"],
            "status_text": status["status_text"],
            "unread": row["unread"] or 0,
            "last_body": row["last_body"] or "",
            "frame": frame_of(row),
        }
        item.update(_frame_payload(row))
        unread += item["unread"]
        friends.append(item)
    friends.sort(key=lambda item: (not item["playing"], not item["online"], item["nickname"]))
    groups = _chat_groups()
    return {"friends": friends, "unread": unread, "groups": groups}


def _chat_groups():
    """当前用户加入的群聊列表，带成员数与最后一条消息。"""
    uid = g.user["id"]
    rows = get_db().execute(
        "SELECT cg.*, "
        "(SELECT COUNT(*) FROM group_members gm WHERE gm.group_id=cg.id) AS member_count, "
        "(SELECT gm2.body FROM group_messages gm2 WHERE gm2.group_id=cg.id ORDER BY gm2.id DESC LIMIT 1) AS last_body "
        "FROM chat_groups cg JOIN group_members m ON m.group_id=cg.id "
        "WHERE m.user_id=? ORDER BY cg.id DESC", (uid,)).fetchall()
    groups = []
    for r in rows:
        groups.append({
            "id": r["id"], "name": r["name"], "owner_id": r["owner_id"],
            "member_count": r["member_count"] or 0,
            "last_body": r["last_body"] or "",
        })
    return groups


def _group_of(gid):
    """当前用户必须已加入该群，否则 404。"""
    row = get_db().execute(
        "SELECT cg.*, m.role FROM chat_groups cg JOIN group_members m ON m.group_id=cg.id "
        "WHERE cg.id=? AND m.user_id=?", (gid, g.user["id"])).fetchone()
    if row is None:
        abort(404)
    return row


def _group_messages(gid):
    """内部辅助函数：group messages。
    """
    rows = get_db().execute(
        "SELECT gm2.*, u.nickname, u.username FROM group_messages gm2 "
        "JOIN users u ON u.id=gm2.sender_id "
        "WHERE gm2.group_id=? ORDER BY gm2.id", (gid,)).fetchall()
    return [{
        "id": row["id"], "mine": row["sender_id"] == g.user["id"],
        "sender": row["nickname"], "username": row["username"],
        "sender_id": row["sender_id"],
        "body": row["body"], "at": (row["created_at"] or "")[11:16],
    } for row in rows]


def _group_member_rows(gid):
    """内部辅助函数：group member rows。
    """
    rows = get_db().execute(
        "SELECT m.*, u.nickname, u.username FROM group_members m "
        "JOIN users u ON u.id=m.user_id WHERE m.group_id=? ORDER BY m.role='owner' DESC, m.joined_at, u.nickname",
        (gid,)).fetchall()
    return [{"id": r["user_id"], "nickname": r["nickname"], "username": r["username"],
             "role": r["role"]} for r in rows]


def _friend_of(uid):
    """内部辅助函数：friend of。
    """
    row = get_db().execute(
        "SELECT u.* FROM friends f JOIN users u ON u.id=f.friend_id WHERE f.user_id=? AND f.friend_id=?",
        (g.user["id"], uid)).fetchone()
    if row is None:
        abort(404)
    return row


def _are_friends(a, b):
    """内部辅助函数：are friends。
    """
    if not a or not b or int(a) == int(b):
        return False
    return get_db().execute(
        "SELECT 1 FROM friends WHERE user_id=? AND friend_id=?", (int(a), int(b))).fetchone() is not None


def _pending_friend_request(from_id, to_id):
    """内部辅助函数：pending friend request。
    """
    return get_db().execute(
        "SELECT * FROM friend_requests WHERE from_id=? AND to_id=? AND status='pending' "
        "ORDER BY id DESC LIMIT 1", (int(from_id), int(to_id))).fetchone()


def _make_friends(db, a, b):
    """内部辅助函数：make friends。
    """
    db.execute("INSERT OR IGNORE INTO friends (user_id, friend_id) VALUES (?,?)", (int(a), int(b)))
    db.execute("INSERT OR IGNORE INTO friends (user_id, friend_id) VALUES (?,?)", (int(b), int(a)))


def _thread_messages(uid):
    """内部辅助函数：thread messages。
    """
    rows = get_db().execute(
        "SELECT * FROM messages WHERE (sender_id=? AND recipient_id=?) OR (sender_id=? AND recipient_id=?) ORDER BY id",
        (g.user["id"], uid, uid, g.user["id"])).fetchall()
    return [{
        "id": row["id"], "mine": row["sender_id"] == g.user["id"],
        "body": row["body"], "at": (row["created_at"] or "")[11:16],
    } for row in rows]


@app.route("/chat")
@login_required
def chat():
    """处理请求 /chat。
    """
    with_id = request.args.get("with", type=int)
    with_group = request.args.get("group", type=int)
    friend = None
    messages = []
    friend_status = None
    group = None
    group_members = []
    if with_id:
        friend = _friend_of(with_id)
        get_db().execute(
            "UPDATE messages SET read_at=datetime('now','localtime') WHERE sender_id=? AND recipient_id=? AND read_at IS NULL",
            (with_id, g.user["id"]))
        get_db().commit()
        messages = _thread_messages(with_id)
        friend_status = _presence_status(friend)
    elif with_group:
        group = _group_of(with_group)
        messages = _group_messages(with_group)
        group_members = _group_member_rows(with_group)
    return render_template("chat.html", with_id=with_id, with_group=with_group,
                           friend=friend, messages=messages,
                           friend_status=friend_status,
                           group=group, group_members=group_members,
                           chat=chat_snapshot())


@app.route("/chat/thread/<int:uid>")
@login_required
def chat_thread(uid):
    """处理请求 /chat/thread/<int:uid>。
    """
    friend = _friend_of(uid)
    get_db().execute(
        "UPDATE messages SET read_at=datetime('now','localtime') WHERE sender_id=? AND recipient_id=? AND read_at IS NULL",
        (uid, g.user["id"]))
    get_db().commit()
    status = _presence_status(friend)
    payload = {"id": friend["id"], "nickname": friend["nickname"], "username": friend["username"],
               "status_text": status["status_text"], "playing": status["playing"],
               "online": status["online"]}
    payload.update(_frame_payload(friend))
    return jsonify(ok=True, friend=payload, messages=_thread_messages(uid), chat=chat_snapshot())


@app.route("/chat/thread/<int:uid>", methods=["POST"])
@login_required
def chat_send(uid):
    """处理请求 /chat/thread/<int:uid>。
    """
    _friend_of(uid)
    body = (request.form.get("body") or "").strip()
    if not body or len(body) > 500:
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify(ok=False, error="消息需要 1 到 500 个字。"), 400
        flash("消息需要 1 到 500 个字。", "error")
        return redirect(url_for("chat", **{"with": uid}))
    get_db().execute(
        "INSERT INTO messages (sender_id, recipient_id, body) VALUES (?,?,?)",
        (g.user["id"], uid, body))
    get_db().commit()
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify(ok=True, messages=_thread_messages(uid), chat=chat_snapshot())
    return redirect(url_for("chat", **{"with": uid}))


# ---------------------------------------------------------------- 好友（与聊天分开）
@app.route("/friends")
@login_required
def friends_page():
    """处理请求 /friends。
    """
    uid = g.user["id"]
    db = get_db()
    rows = db.execute(
        "SELECT u.* FROM friends f JOIN users u ON u.id=f.friend_id WHERE f.user_id=? ORDER BY u.nickname",
        (uid,)).fetchall()
    friend_list = []
    for r in rows:
        st = _presence_status(r)
        friend_list.append({
            "id": r["id"], "username": r["username"], "nickname": r["nickname"],
            "status_text": st["status_text"], "playing": st["playing"], "online": st["online"],
            "frame": frame_of(r),
        })
    friend_list.sort(key=lambda x: (not x["playing"], not x["online"], x["nickname"]))
    incoming = db.execute(
        "SELECT fr.*, u.username AS username, u.nickname AS nickname, u.frame, u.is_admin "
        "FROM friend_requests fr JOIN users u ON u.id=fr.from_id "
        "WHERE fr.to_id=? AND fr.status='pending' ORDER BY fr.id DESC", (uid,)).fetchall()
    outgoing = db.execute(
        "SELECT fr.*, u.username AS username, u.nickname AS nickname "
        "FROM friend_requests fr JOIN users u ON u.id=fr.to_id "
        "WHERE fr.from_id=? AND fr.status='pending' ORDER BY fr.id DESC", (uid,)).fetchall()
    return render_template("friends.html", friends=friend_list, incoming=incoming, outgoing=outgoing)


@app.route("/friends/request", methods=["POST"])
@login_required
def friend_request_send():
    """处理请求 /friends/request。
    """
    name = (request.form.get("username") or "").strip()
    note = (request.form.get("message") or "").strip()[:200]
    db = get_db()
    other = db.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()

    def back(text, kind="error"):
        """获取安全的返回地址（仅允许站内相对路径）。
        """
        flash(text, kind)
        return redirect(url_for("friends_page"))

    if other is None:
        return back("没有这个账户。")
    if other["id"] == g.user["id"]:
        return back("不能添加自己。")
    if _are_friends(g.user["id"], other["id"]):
        return back("你们已经是好友了。", "info")
    if _pending_friend_request(g.user["id"], other["id"]):
        return back("已发送过好友申请，等待对方处理。", "info")
    # 对方已经向我申请过：直接互相接受，避免两边各挂一条
    incoming = _pending_friend_request(other["id"], g.user["id"])
    if incoming:
        _make_friends(db, g.user["id"], other["id"])
        db.execute("UPDATE friend_requests SET status='accepted', acted_at=datetime('now','localtime') WHERE id=?",
                   (incoming["id"],))
        db.commit()
        return back("你们已经成为好友。".format(), "success")
    db.execute("INSERT INTO friend_requests (from_id, to_id, message) VALUES (?,?,?)",
               (g.user["id"], other["id"], note))
    db.commit()
    return back("好友申请已发送给 {}。".format(other["nickname"]), "success")


@app.route("/friends/request/<int:rid>/<action>", methods=["POST"])
@login_required
def friend_request_handle(rid, action):
    """处理请求 /friends/request/<int:rid>/<action>。
    """
    db = get_db()
    req = db.execute("SELECT * FROM friend_requests WHERE id=?", (rid,)).fetchone()
    if req is None:
        abort(404)
    if req["to_id"] != g.user["id"]:
        abort(403)
    if req["status"] != "pending":
        flash("该好友申请已经处理过了。", "info")
        return redirect(url_for("friends_page"))
    if action == "accept":
        _make_friends(db, req["from_id"], req["to_id"])
        db.execute("UPDATE friend_requests SET status='accepted', acted_at=datetime('now','localtime') WHERE id=?",
                   (rid,))
        flash("已同意好友申请。", "success")
    elif action == "reject":
        db.execute("UPDATE friend_requests SET status='rejected', acted_at=datetime('now','localtime') WHERE id=?",
                   (rid,))
        flash("已拒绝好友申请。", "success")
    else:
        abort(404)
    db.commit()
    return redirect(url_for("friends_page"))


@app.route("/friends/request/<int:rid>/cancel", methods=["POST"])
@login_required
def friend_request_cancel(rid):
    """处理请求 /friends/request/<int:rid>/cancel。
    """
    db = get_db()
    req = db.execute("SELECT * FROM friend_requests WHERE id=?", (rid,)).fetchone()
    if req is None:
        abort(404)
    if req["from_id"] != g.user["id"] or req["status"] != "pending":
        flash("只能撤回自己发出且未处理的申请。", "error")
        return redirect(url_for("friends_page"))
    db.execute("UPDATE friend_requests SET status='cancelled', acted_at=datetime('now','localtime') WHERE id=?",
               (rid,))
    db.commit()
    flash("已撤回好友申请。", "success")
    return redirect(url_for("friends_page"))


@app.route("/chat/add", methods=["POST"])
@login_required
def chat_add():
    """兼容旧入口：现在一律走好友申请流程。"""
    return friend_request_send()


@app.route("/chat/poll")
@login_required
def chat_poll():
    """处理请求 /chat/poll。
    """
    payload = {"ok": True, "chat": chat_snapshot()}
    uid = request.args.get("with", type=int)
    if uid:
        _friend_of(uid)
        payload["messages"] = _thread_messages(uid)
    return jsonify(payload)


# ---------------------------------------------------------------- 群聊
@app.route("/chat/group/create", methods=["POST"])
@login_required
def chat_group_create():
    """处理请求 /chat/group/create。
    """
    name = (request.form.get("name") or "").strip()
    member_ids = request.form.getlist("members")
    db = get_db()
    if len(name) < 2:
        flash("群聊名称至少 2 个字。", "error")
        return redirect(url_for("chat"))
    picks = []
    for raw in member_ids:
        try:
            fid = int(raw)
        except (TypeError, ValueError):
            continue
        if fid == g.user["id"]:
            continue
        if not _are_friends(g.user["id"], fid):
            continue
        picks.append(fid)
    picks = list(dict.fromkeys(picks))
    cur = db.execute("INSERT INTO chat_groups (name, owner_id) VALUES (?,?)", (name[:40], g.user["id"]))
    gid = cur.lastrowid
    db.execute("INSERT INTO group_members (group_id, user_id, role) VALUES (?,?,?)",
               (gid, g.user["id"], "owner"))
    for fid in picks:
        db.execute("INSERT OR IGNORE INTO group_members (group_id, user_id, role) VALUES (?,?,?)",
                   (gid, fid, "member"))
    db.commit()
    flash("群聊「{}」已创建。".format(name[:40]), "success")
    return redirect(url_for("chat", **{"group": gid}))


@app.route("/chat/group/<int:gid>")
@login_required
def chat_group(gid):
    """处理请求 /chat/group/<int:gid>。
    """
    group = _group_of(gid)
    return jsonify(ok=True, group={"id": group["id"], "name": group["name"], "owner_id": group["owner_id"]},
                   members=_group_member_rows(gid), messages=_group_messages(gid), chat=chat_snapshot())


@app.route("/chat/group/<int:gid>", methods=["POST"])
@login_required
def chat_group_send(gid):
    """处理请求 /chat/group/<int:gid>。
    """
    _group_of(gid)
    body = (request.form.get("body") or "").strip()
    if not body or len(body) > 500:
        return jsonify(ok=False, error="消息需要 1 到 500 个字。"), 400
    get_db().execute(
        "INSERT INTO group_messages (group_id, sender_id, body) VALUES (?,?,?)",
        (gid, g.user["id"], body))
    get_db().commit()
    return jsonify(ok=True, messages=_group_messages(gid), chat=chat_snapshot())


@app.route("/chat/group/poll")
@login_required
def chat_group_poll():
    """处理请求 /chat/group/poll。
    """
    payload = {"ok": True, "chat": chat_snapshot()}
    gid = request.args.get("group", type=int)
    if gid:
        _group_of(gid)
        payload["messages"] = _group_messages(gid)
        payload["members"] = _group_member_rows(gid)
    return jsonify(payload)


@app.route("/chat/group/<int:gid>/leave", methods=["POST"])
@login_required
def chat_group_leave(gid):
    """处理请求 /chat/group/<int:gid>/leave。
    """
    group = _group_of(gid)
    db = get_db()
    if group["role"] == "owner":
        db.execute("DELETE FROM group_members WHERE group_id=?", (gid,))
        db.execute("DELETE FROM group_messages WHERE group_id=?", (gid,))
        db.execute("DELETE FROM chat_groups WHERE id=?", (gid,))
        db.commit()
        flash("已解散群聊。", "success")
    else:
        db.execute("DELETE FROM group_members WHERE group_id=? AND user_id=?", (gid, g.user["id"]))
        db.commit()
        flash("已退出群聊。", "success")
    return redirect(url_for("chat"))


# ---------------------------------------------------------------- 个人资料
def _profile_page_context(user, is_own):
    """Steam 风格个人资料页的数据；个人主页与编辑页共用。"""
    db = get_db()
    stats = db.execute("SELECT COUNT(*), COALESCE(SUM(playtime_min),0) FROM library WHERE user_id=?", (user["id"],)).fetchone()
    recent_rows = db.execute(
        "SELECT g.*, (g.price_cents * (100 - g.discount) / 100) AS final_cents, l.playtime_min, l.last_played FROM library l "
        "JOIN games g ON g.id=l.game_id WHERE l.user_id=? AND l.last_played IS NOT NULL ORDER BY l.last_played DESC LIMIT 3",
        (user["id"],)).fetchall()
    recent = []
    for r in recent_rows:
        gm = game_view(r)
        gm.update(playtime_min=r["playtime_min"], last_played=r["last_played"][:10])
        recent.append(gm)
    reviews = db.execute("SELECT r.*, g.name FROM reviews r JOIN games g ON g.id=r.game_id WHERE r.user_id=? "
                         "ORDER BY r.created_at DESC LIMIT 5", (user["id"],)).fetchall()
    review_count = db.execute("SELECT COUNT(*) FROM reviews WHERE user_id=?", (user["id"],)).fetchone()[0]
    wish_count = db.execute("SELECT COUNT(*) FROM wishlist WHERE user_id=?", (user["id"],)).fetchone()[0]
    # 等级按经验值计算：200 经验升 1 级（规则管理员可配置）。
    level, level_progress, level_color = level_info(user)
    user_exp = int(user["exp"] if "exp" in user.keys() else 0)
    # Steam 风格个人页：好友列表与愿望单展示
    friend_rows = db.execute(
        "SELECT u.id, u.username, u.nickname, u.last_seen, u.frame, u.is_admin "
        "FROM friends f JOIN users u ON u.id=f.friend_id WHERE f.user_id=? "
        "ORDER BY u.nickname LIMIT 12", (user["id"],)).fetchall()
    profile_friends = []
    for r in friend_rows:
        profile_friends.append({
            "id": r["id"], "username": r["username"], "nickname": r["nickname"],
            "frame": frame_of(r), "online": _is_online(r["last_seen"]),
        })
    profile_friends.sort(key=lambda item: (not item["online"], item["nickname"]))
    friend_state = ""
    if g.user and not is_own:
        if _are_friends(g.user["id"], user["id"]):
            friend_state = "friends"
        elif _pending_friend_request(g.user["id"], user["id"]):
            friend_state = "sent"
        elif _pending_friend_request(user["id"], g.user["id"]):
            friend_state = "incoming"
    wish_games = db.execute(
        "SELECT g.* FROM wishlist w JOIN games g ON g.id=w.game_id "
        "WHERE w.user_id=? ORDER BY w.added_at DESC LIMIT 6", (user["id"],)).fetchall()
    bg_map = {b["id"]: b for b in load_backgrounds()}
    equipped_bg = bg_map.get((user["background"] or ""))
    owned_bg_list = []
    frame_choices = []
    developer = is_developer(user["id"])
    if is_own:
        owned_bgs = {r[0] for r in db.execute(
            "SELECT bg_id FROM background_owns WHERE user_id=?", (user["id"],))}
        owned_bg_list = [bg_map[i] for i in owned_bgs if i in bg_map]
        frame_choices = [("", "默认（按身份自动）"), ("none", "不显示头像框")]
        if user["is_admin"]:
            frame_choices.append(("admin", "管理员头像框"))
        if developer:
            frame_choices.append(("developer", "开发者头像框"))
        for r in db.execute("SELECT i.id, i.name FROM point_inventory inv JOIN point_items i "
                            "ON i.id=inv.item_id WHERE inv.user_id=? AND i.kind='frame' ORDER BY i.name",
                            (user["id"],)):
            frame_choices.append(("item:%d" % r["id"], "边框：%s" % r["name"]))
    # 四类 token 资源：已拥有的资源清单（个人主页可切换装备）
    owned_token_groups = {}
    for folder in TOKEN_FOLDERS:
        all_items = load_token_items(folder)
        by_id = {it["id"]: it for it in all_items}
        owned_ids = {r[0] for r in db.execute(
            "SELECT item_id FROM token_owns WHERE user_id=? AND folder=?", (user["id"], folder))}
        owned_token_groups[folder] = [by_id[i] for i in owned_ids if i in by_id]
    return dict(profile=user, game_count=stats[0], hours=stats[1] / 60.0,
                recent=recent, reviews=reviews, review_count=review_count, wish_count=wish_count,
                level=level, level_progress=level_progress, level_color=level_color, user_exp=user_exp,
                presence=_presence_status(user), equipped_bg=equipped_bg,
                owned_bg_list=owned_bg_list, frame_choices=frame_choices,
                owned_token_groups=owned_token_groups,
                current_frame_choice=(user["frame"] or ""), is_own_profile=is_own,
                profile_friends=profile_friends, wish_games=wish_games,
                friend_state=friend_state)


@app.route("/profile/<username>")
def profile(username):
    """处理请求 /profile/<username>。
    """
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if user is None:
        abort(404)
    is_own = bool(g.user and g.user["id"] == user["id"])
    return render_template("profile.html", **_profile_page_context(user, is_own))


@app.route("/profile/edit", methods=["GET", "POST"])
@login_required
def edit_profile():
    """处理请求 /profile/edit。
    """
    db = get_db()
    if request.method == "POST":
        nickname = (request.form.get("nickname") or "").strip()[:32]
        bio = (request.form.get("bio") or "").strip()[:500]
        hue = request.form.get("hue", type=int) or 200
        if not nickname:
            flash("昵称不能为空。", "error")
            return redirect(url_for("edit_profile"))
        avatar_file = request.files.get("avatar")
        if avatar_file is not None and avatar_file.filename:
            err = save_user_avatar(g.user["id"], avatar_file)
            if err:
                flash(err, "error")
                return redirect(url_for("edit_profile"))
        db.execute("UPDATE users SET nickname=?, bio=?, hue=? WHERE id=?", (nickname, bio, hue % 360, g.user["id"]))
        db.commit()
        flash("个人资料已保存。", "success")
        return redirect(url_for("edit_profile"))
    user = db.execute("SELECT * FROM users WHERE id=?", (g.user["id"],)).fetchone()
    ctx = _profile_page_context(user, True)
    ctx["edit_mode"] = True
    return render_template("profile.html", **ctx)


@app.route("/profile/avatar/reset", methods=["POST"])
@login_required
def reset_avatar():
    """处理请求 /profile/avatar/reset。
    """
    uid = g.user["id"]
    path = os.path.join(AVATAR_ROOT, "%d.png" % uid)
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass
    db = get_db()
    db.execute("UPDATE users SET avatar='' WHERE id=?", (uid,))
    db.commit()
    flash("已恢复默认头像。", "success")
    return redirect(url_for("edit_profile"))


# ---------------------------------------------------------------- 社区 / 关于 / 客服
def live_promotions():
    """Live promotions。
    """
    db = get_db()
    today = date.today().isoformat()
    db.execute("UPDATE promotions SET status='ended' WHERE status!='ended' AND ends_on < ?", (today,))
    db.execute(
        "UPDATE promotions SET status='live' WHERE status='scheduled' AND starts_on <= ? AND ends_on >= ?",
        (today, today))
    db.commit()
    return db.execute(
        "SELECT p.*, g.name AS gname FROM promotions p JOIN games g ON g.id=p.game_id "
        "WHERE p.status='live' ORDER BY p.id DESC LIMIT 6").fetchall()


def _topic_query(gid=None):
    """内部辅助函数：topic query。
    """
    sql = ("SELECT t.*, u.nickname, u.username, g.name AS gname, "
           "(SELECT COUNT(*) FROM topic_posts p WHERE p.topic_id=t.id) AS replies "
           "FROM topics t JOIN users u ON u.id=t.user_id "
           "LEFT JOIN games g ON g.id=t.game_id ")
    if gid:
        return get_db().execute(sql + "WHERE t.game_id=? ORDER BY t.id DESC", (gid,)).fetchall()
    return get_db().execute(sql + "ORDER BY t.id DESC LIMIT 40").fetchall()


@app.route("/community")
def community():
    """处理请求 /community。
    """
    if not permission_enabled("community"):
        flash("管理员已关闭社区功能。", "info")
        return redirect(url_for("index"))
    db = get_db()
    section = request.args.get("section") or "discuss"
    if section not in ("discuss", "guides", "workshop"):
        section = "discuss"
    gid = request.args.get("gid", type=int)
    game = get_game(gid) if gid else None
    topics = _topic_query(gid) if section == "discuss" else []
    guides = db.execute(
        "SELECT d.*, u.nickname, g.name AS gname FROM guides d JOIN users u ON u.id=d.user_id "
        "JOIN games g ON g.id=d.game_id " + ("WHERE d.game_id=? " if gid else "") + "ORDER BY d.id DESC LIMIT 40",
        ((gid,) if gid else ())).fetchall() if section == "guides" else []
    workshop = db.execute(
        "SELECT w.*, u.nickname, g.name AS gname FROM workshop_items w JOIN users u ON u.id=w.user_id "
        "JOIN games g ON g.id=w.game_id " + ("WHERE w.game_id=? " if gid else "") + "ORDER BY w.id DESC LIMIT 40",
        ((gid,) if gid else ())).fetchall() if section == "workshop" else []
    hubs = db.execute(
        "SELECT g.id, g.name, "
        "(SELECT COUNT(*) FROM topics t WHERE t.game_id=g.id) AS topics, "
        "(SELECT COUNT(*) FROM guides d WHERE d.game_id=g.id) AS guides "
        "FROM games g ORDER BY topics DESC, g.sales DESC LIMIT 12").fetchall()
    reviews = db.execute(
        "SELECT r.*, u.nickname, g.name, g.id AS gid FROM reviews r JOIN users u ON u.id=r.user_id "
        "JOIN games g ON g.id=r.game_id ORDER BY r.created_at DESC LIMIT 8").fetchall()
    return render_template(
        "community.html", section=section, game=game, topics=topics, guides=guides,
        workshop=workshop, hubs=hubs, reviews=reviews, games=query_games(order="name COLLATE NOCASE ASC"))


@app.route("/community/topic/new", methods=["POST"])
@login_required
def topic_new():
    """处理请求 /community/topic/new。
    """
    title = (request.form.get("title") or "").strip()
    body = (request.form.get("body") or "").strip()
    gid = request.form.get("gid", type=int)
    if gid:
        get_game(gid)
    if len(title) < 2 or len(body) < 5:
        flash("标题至少 2 个字，正文至少 5 个字。", "error")
        return redirect(url_for("community", section="discuss", gid=gid))
    db = get_db()
    cur = db.execute(
        "INSERT INTO topics (game_id, user_id, title, body) VALUES (?,?,?,?)",
        (gid, g.user["id"], title, body))
    rules = points_rules()
    add_points(db, g.user["id"], rules["topic"], "社区发文")
    add_exp(db, g.user["id"], rules["exp_topic"], "社区发文", community=True)
    db.commit()
    flash("发帖成功，获得 {} 点。".format(rules["topic"]), "success")
    return redirect(url_for("topic_page", tid=cur.lastrowid))


@app.route("/community/topic/<int:tid>", methods=["GET", "POST"])
def topic_page(tid):
    """处理请求 /community/topic/<int:tid>。
    """
    db = get_db()
    topic = db.execute(
        "SELECT t.*, u.nickname, u.username, g.name AS gname FROM topics t "
        "JOIN users u ON u.id=t.user_id LEFT JOIN games g ON g.id=t.game_id WHERE t.id=?", (tid,)).fetchone()
    if topic is None:
        abort(404)
    if request.method == "POST":
        if g.user is None:
            return redirect(url_for("login", next=request.path))
        body = (request.form.get("body") or "").strip()
        if len(body) < 2:
            flash("回复至少 2 个字。", "error")
        else:
            db.execute("INSERT INTO topic_posts (topic_id, user_id, body) VALUES (?,?,?)", (tid, g.user["id"], body))
            rules = points_rules()
            add_points(db, g.user["id"], rules["reply"], "社区回复")
            add_exp(db, g.user["id"], rules["exp_reply"], "社区回复", community=True)
            db.commit()
            return redirect(url_for("topic_page", tid=tid))
    posts = db.execute(
        "SELECT p.*, u.nickname, u.username FROM topic_posts p JOIN users u ON u.id=p.user_id "
        "WHERE p.topic_id=? ORDER BY p.id", (tid,)).fetchall()
    return render_template("topic.html", topic=topic, posts=posts)


@app.route("/community/guide/new", methods=["POST"])
@login_required
def guide_new():
    """处理请求 /community/guide/new。
    """
    title = (request.form.get("title") or "").strip()
    body = (request.form.get("body") or "").strip()
    gid = request.form.get("gid", type=int)
    if not gid:
        flash("请选择指南对应的游戏。", "error")
        return redirect(url_for("community", section="guides"))
    get_game(gid)
    if len(title) < 2 or len(body) < 10:
        flash("标题至少 2 个字，正文至少 10 个字。", "error")
        return redirect(url_for("community", section="guides", gid=gid))
    cur = get_db().execute(
        "INSERT INTO guides (game_id, user_id, title, body) VALUES (?,?,?,?)",
        (gid, g.user["id"], title, body))
    get_db().commit()
    return redirect(url_for("guide_page", did=cur.lastrowid))


@app.route("/community/guide/<int:did>")
def guide_page(did):
    """处理请求 /community/guide/<int:did>。
    """
    guide = get_db().execute(
        "SELECT d.*, u.nickname, u.username, g.name AS gname FROM guides d "
        "JOIN users u ON u.id=d.user_id JOIN games g ON g.id=d.game_id WHERE d.id=?", (did,)).fetchone()
    if guide is None:
        abort(404)
    return render_template("guide.html", guide=guide)


@app.route("/community/workshop/new", methods=["POST"])
@login_required
def workshop_new():
    """处理请求 /community/workshop/new。
    """
    title = (request.form.get("title") or "").strip()
    summary = (request.form.get("summary") or "").strip()
    gid = request.form.get("gid", type=int)
    if not gid or len(title) < 2 or len(summary) < 5:
        flash("请选择游戏，并写上标题和简介。", "error")
        return redirect(url_for("community", section="workshop", gid=gid))
    get_game(gid)
    get_db().execute(
        "INSERT INTO workshop_items (game_id, user_id, title, summary, hue) VALUES (?,?,?,?,?)",
        (gid, g.user["id"], title, summary, secrets.randbelow(360)))
    get_db().commit()
    flash("工坊物品已发布。", "success")
    return redirect(url_for("community", section="workshop", gid=gid))


@app.route("/about")
def about():
    """处理请求 /about。
    """
    db = get_db()
    stats = dict(games=db.execute("SELECT COUNT(*) FROM games").fetchone()[0],
                 users=db.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                 reviews=db.execute("SELECT COUNT(*) FROM reviews").fetchone()[0])
    return render_template("about.html", stats=stats)


@app.route("/terms")
def terms():
    """处理请求 /terms。
    """
    return render_template("terms.html")


@app.route("/support")
def support():
    """处理请求 /support。
    """
    return render_template("support.html")


# ---------------------------------------------------------------- YQZXHUB NEXT 门户
def _media_bundle(gid):
    """内部辅助函数：media bundle。
    """
    rows = get_db().execute(
        "SELECT * FROM game_media WHERE game_id=? ORDER BY sort_order, id", (gid,)).fetchall()
    bundle = {"home": None, "store": None, "video": None, "icon": None, "logo": None,
              "library": None, "shots": []}
    for row in rows:
        if row["kind"] == "shot":
            bundle["shots"].append(row)
        elif row["kind"] in ("home", "store", "video", "icon", "logo", "library") and bundle[row["kind"]] is None:
            bundle[row["kind"]] = row
    return bundle


def _looks_like_media(data, ext):
    """内部辅助函数：looks like media。
    """
    if ext in (".jpg", ".jpeg"):
        return data[:3] == b"\xff\xd8\xff"
    if ext == ".png":
        return data[:8] == b"\x89PNG\r\n\x1a\n"
    if ext == ".gif":
        return data[:6] in (b"GIF87a", b"GIF89a")
    if ext == ".webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if ext == ".mp4":
        return len(data) > 12 and data[4:8] == b"ftyp"
    if ext == ".webm":
        return data[:4] == b"\x1a\x45\xdf\xa3"
    return False


def _drop_media_kind(db, gid, kind):
    """内部辅助函数：drop media kind。
    """
    rows = db.execute("SELECT stored_name FROM game_media WHERE game_id=? AND kind=?", (gid, kind)).fetchall()
    for row in rows:
        path = os.path.join(MEDIA_ROOT, str(gid), row["stored_name"])
        if os.path.isfile(path):
            os.remove(path)
    db.execute("DELETE FROM game_media WHERE game_id=? AND kind=?", (gid, kind))


def _save_media_upload(gid, kind, storage):
    """内部辅助函数：save media upload。
    """
    if storage is None or not storage.filename:
        flash("请选择文件。", "error")
        return False
    ext = os.path.splitext(storage.filename)[1].lower()
    if kind == "video":
        if ext not in VIDEO_EXTS:
            flash("视频请使用 MP4 或 WebM。", "error")
            return False
    elif ext not in IMAGE_EXTS:
        flash("图片请使用 PNG、JPG、WEBP 或 GIF。", "error")
        return False
    data = storage.read()
    limit = 32 * 1024 * 1024 if kind == "video" else 8 * 1024 * 1024
    if not data:
        flash("文件是空的。", "error")
        return False
    if len(data) > limit:
        flash("视频不能超过 32MB。" if kind == "video" else "图片不能超过 8MB。", "error")
        return False
    if not _looks_like_media(data, ext):
        flash("文件内容和扩展名不一致。", "error")
        return False
    db = get_db()
    if kind == "shot":
        count = db.execute(
            "SELECT COUNT(*) FROM game_media WHERE game_id=? AND kind='shot'", (gid,)).fetchone()[0]
        if count >= 8:
            flash("实际截图最多 8 张。", "error")
            return False
        order = count + 1
    else:
        _drop_media_kind(db, gid, kind)
        order = 0
    stored = "{}-{}{}".format(kind, secrets.token_hex(8), ext)
    folder = os.path.join(MEDIA_ROOT, str(gid))
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, stored), "wb") as handle:
        handle.write(data)
    original = os.path.basename(storage.filename)[:80]
    db.execute(
        "INSERT INTO game_media (game_id, kind, filename, stored_name, sort_order) VALUES (?,?,?,?,?)",
        (gid, kind, original, stored, order))
    db.commit()
    return True


def can_manage_game(gid, uid=None):
    """判断用户是否可管理应用：本人拥有，或被拥有者共享（团队协作者）。"""
    uid = uid or (g.user["id"] if g.user else 0)
    if not uid:
        return False
    db = get_db()
    if db.execute("SELECT 1 FROM games WHERE id=? AND owner_id=?", (gid, uid)).fetchone():
        return True
    return db.execute(
        "SELECT 1 FROM game_shares WHERE game_id=? AND user_id=? AND status='accepted'",
        (gid, uid)).fetchone() is not None


def get_owned_game(gid):
    """获取当前用户可管理的应用（拥有或共享），否则 404。"""
    db = get_db()
    if can_manage_game(gid):
        row = db.execute("SELECT {} FROM games WHERE id=?".format(GAME_COLS), (gid,)).fetchone()
        if row is not None:
            return game_view(row)
    abort(404)


def _save_store_fields(gid, quiet=False):
    """从表单读取并保存商店页字段，返回是否成功。quiet=True 时不弹提示（供自动保存使用）。"""
    name = (request.form.get("name") or "").strip()
    if len(name) < 2:
        if not quiet:
            flash("名称至少 2 个字。", "error")
        return False
    short_desc = (request.form.get("short_desc") or "").strip()
    about = (request.form.get("about") or "").strip()
    developer = (request.form.get("developer") or "").strip() or g.user["nickname"]
    publisher = (request.form.get("publisher") or "").strip() or g.user["nickname"]
    picked = request.form.getlist("tag")
    custom = [t.strip() for t in (request.form.get("tags") or "").replace("，", ",").split(",") if t.strip()]
    tags = ",".join(list(dict.fromkeys(picked + custom)))
    product_type = request.form.get("product_type") if request.form.get("product_type") in ("game", "software") else "game"
    coming_soon = 1 if request.form.get("coming_soon") else 0
    featured = 1 if request.form.get("featured") else 0
    release_date = (request.form.get("release_date") or "").strip() or date.today().isoformat()
    languages = (request.form.get("languages") or "简体中文").strip()
    features = (request.form.get("features") or "单人").strip()
    os_ = ",".join(request.form.getlist("os")) or "win"
    spec_fields = (
        ("os", "操作系统"), ("cpu", "处理器"), ("ram", "内存"),
        ("gpu", "显卡"), ("disk", "存储空间"), ("note", "备注"),
    )

    def pack_spec(prefix):
        """Pack spec。
        """
        data = {}
        for key, label in spec_fields:
            value = (request.form.get("{}_{}".format(prefix, key)) or "").strip()
            if value:
                data[label] = value
        return json.dumps(data, ensure_ascii=False)

    min_req = pack_spec("min")
    rec_req = pack_spec("rec")
    get_db().execute(
        "UPDATE games SET name=?, short_desc=?, about=?, developer=?, publisher=?, tags=?, price_cents=0, "
        "discount=0, coming_soon=?, featured=?, release_date=?, languages=?, features=?, os=?, "
        "product_type=?, min_req=?, rec_req=? WHERE id=?",
        (name, short_desc, about, developer, publisher, tags,
         coming_soon, featured, release_date, languages, features, os_, product_type, min_req, rec_req, gid))
    get_db().commit()
    _write_app_settings(gid)
    if not quiet:
        flash("已保存。", "success")
    return True


@app.route("/partner")
@login_required
def partner_dashboard():
    """处理请求 /partner。
    """
    rows = get_db().execute("SELECT {} FROM games WHERE owner_id=? ORDER BY id DESC".format(GAME_COLS),
                            (g.user["id"],)).fetchall()
    apps = [game_view(r) for r in rows]
    news = [
        ("2026-11-22", "开发者身份需要审核", "开发者注册后由管理员审核，个人开发者绑定 YQZXOJ ID；团队需要至少两名个人开发者。"),
        ("2026-11-21", "商店作品全部免费", "点数只用于点数商店里的装饰。游戏和软件获取不再消耗点数。"),
        ("2026-11-10", "商店展示页可以编辑", "在「商店页面」里修改简介、标签、系统需求和预览。"),
    ]
    developers = _user_developers(only_approved=False)
    # 团队：附加成员信息（人数、待处理邀请）
    team_infos = {}
    my_invites = []
    for d in developers:
        if d["kind"] != "team":
            continue
        members = _developer_members(d["id"])
        accepted = [m for m in members if m["status"] == "accepted"]
        team_infos[d["id"]] = {
            "accepted_count": len(accepted),
            "members": members,
        }
    # 我作为团队成员收到的待处理邀请
    for row in get_db().execute(
            "SELECT m.*, d.name, d.kind, d.status AS dev_status, u.nickname AS owner_nick "
            "FROM developer_members m JOIN developers d ON d.id=m.developer_id "
            "JOIN users u ON u.id=d.owner_id "
            "WHERE m.user_id=? AND m.status='pending' ORDER BY m.id DESC",
            (g.user["id"],)).fetchall():
        my_invites.append(row)
    has_approved_individual = any(
        d["kind"] == "individual" and d["status"] == "approved" for d in developers)
    pending_individual = any(
        d["kind"] == "individual" and d["status"] == "pending" for d in developers)
    has_individual = any(d["kind"] == "individual" for d in developers)
    return render_template("partner/dashboard.html", apps=apps, news=news,
                           developers=developers, has_individual=has_individual,
                           has_approved_individual=has_approved_individual,
                           pending_individual=pending_individual,
                           team_infos=team_infos, my_invites=my_invites,
                           status_labels=DEV_STATUS_LABELS)


def _user_developers(only_approved=True):
    """内部辅助函数：user developers。
    """
    where = "owner_id=? AND status='approved'" if only_approved else "owner_id=?"
    return get_db().execute(
        "SELECT * FROM developers WHERE {} ORDER BY kind, id".format(where),
        (g.user["id"],)).fetchall()


def _developer_members(dev_id, statuses=("accepted", "pending")):
    """内部辅助函数：developer members。
    """
    marks = ",".join("?" * len(statuses))
    return get_db().execute(
        "SELECT m.*, u.username, u.nickname FROM developer_members m "
        "JOIN users u ON u.id=m.user_id "
        "WHERE m.developer_id=? AND m.status IN ({}) ORDER BY m.id".format(marks),
        (dev_id,) + tuple(statuses)).fetchall()


def _approved_personal_developers(exclude_ids=()):
    """所有已通过审核的个人开发者档案（含拥有者昵称），排除指定用户。"""
    rows = get_db().execute(
        "SELECT d.*, u.username, u.nickname FROM developers d "
        "JOIN users u ON u.id=d.owner_id "
        "WHERE d.kind='individual' AND d.status='approved' ORDER BY u.nickname COLLATE NOCASE").fetchall()
    excluded = set(exclude_ids or ())
    return [r for r in rows if r["owner_id"] not in excluded]


DEV_STATUS_LABELS = {"pending": "审核中", "approved": "已通过", "rejected": "未通过"}


@app.route("/partner/developer/new", methods=["GET", "POST"])
@login_required
def partner_new_developer():
    """处理请求 /partner/developer/new。
    """
    kind = request.values.get("kind") or "individual"
    if kind not in ("individual", "team"):
        kind = "individual"
    db = get_db()
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        oj_id = (request.form.get("oj_id") or "").strip()
        if kind == "individual" and not name:
            name = g.user["nickname"]
        if len(name) < 2:
            flash("名称至少 2 个字。", "error")
            return render_template("partner/developer_new.html", kind=kind, name=name, oj_id=oj_id)
        if not oj_id or not (2 <= len(oj_id) <= 40) or not all(
                ch.isalnum() or ch in "_-" for ch in oj_id):
            if kind == "individual":
                flash("请填写 YQZXOJ ID（2-40 位字母、数字、下划线或连字符）。", "error")
                return render_template("partner/developer_new.html", kind=kind, name=name, oj_id=oj_id)
            oj_id = ""  # 团队不强制绑定 OJ ID
        if kind == "individual":
            if db.execute(
                    "SELECT 1 FROM developers WHERE owner_id=? AND kind='individual'",
                    (g.user["id"],)).fetchone():
                flash("你已经有个人开发者身份。可以再创建团队。", "info")
                return redirect(url_for("partner_dashboard"))
            if db.execute("SELECT 1 FROM developers WHERE oj_id=?", (oj_id,)).fetchone():
                flash("这个 YQZXOJ ID 已被其他开发者绑定。", "error")
                return render_template("partner/developer_new.html", kind=kind, name=name, oj_id=oj_id)
            cur = db.execute(
                "INSERT INTO developers (owner_id, kind, name, status, oj_id, status_updated_at) "
                "VALUES (?,?,?, 'pending', ?, datetime('now','localtime'))",
                (g.user["id"], kind, name[:40], oj_id))
            db.execute(
                "INSERT INTO developer_members (developer_id, user_id, role, status, acted_at) "
                "VALUES (?,?,?, 'accepted', datetime('now','localtime'))",
                (cur.lastrowid, g.user["id"], "owner"))
            db.commit()
            flash("已提交个人开发者「{}」注册申请，等待管理员审核。".format(name[:40]), "success")
            return redirect(url_for("partner_dashboard"))
        # 团队：至少邀请 1 名其他已通过审核的个人开发者
        member_ids = request.form.getlist("members")
        if not member_ids:
            flash("团队至少需要 2 名个人开发者：请至少邀请 1 名其他已通过审核的个人开发者。", "error")
            return render_template("partner/developer_new.html", kind=kind, name=name,
                                   members=_approved_personal_developers([g.user["id"]]))
        picks = {}
        for raw in member_ids:
            try:
                did = int(raw)
            except (TypeError, ValueError):
                continue
            row = db.execute(
                "SELECT d.*, u.username FROM developers d JOIN users u ON u.id=d.owner_id "
                "WHERE d.id=? AND d.kind='individual' AND d.status='approved' AND d.owner_id!=?",
                (did, g.user["id"])).fetchone()
            if row is not None:
                picks[did] = row
        if len(picks) < 1:
            flash("邀请名单里至少要有一位其他已通过审核的个人开发者。", "error")
            return render_template("partner/developer_new.html", kind=kind, name=name,
                                   members=_approved_personal_developers([g.user["id"]]))
        cur = db.execute(
            "INSERT INTO developers (owner_id, kind, name, status, oj_id, status_updated_at) "
            "VALUES (?,?,?, 'pending', '', datetime('now','localtime'))",
            (g.user["id"], "team", name[:40]))
        dev_id = cur.lastrowid
        db.execute(
            "INSERT INTO developer_members (developer_id, user_id, role, status, acted_at) "
            "VALUES (?,?,?, 'accepted', datetime('now','localtime'))",
            (dev_id, g.user["id"], "owner"))
        for did in picks:
            db.execute(
                "INSERT INTO developer_members (developer_id, user_id, role, status) "
                "VALUES (?,?,?, 'pending')", (dev_id, picks[did]["owner_id"], "member"))
        db.commit()
        flash("团队「{}」已创建，邀请已发出；成员全部接受后即可用于发行。".format(name[:40]), "success")
        return redirect(url_for("partner_dashboard"))
    members = _approved_personal_developers([g.user["id"]])
    return render_template("partner/developer_new.html", kind=kind,
                           name=request.args.get("name", ""), oj_id="", members=members)


@app.route("/partner/team")
@login_required
def partner_team():
    """团队管理：认证状态、成员、收到的邀请、邀请已认证开发者。"""
    db = get_db()
    developers = _user_developers(only_approved=False)
    teams = []
    for d in developers:
        if d["kind"] != "team":
            continue
        members = _developer_members(d["id"])
        teams.append({
            "dev": d,
            "members": members,
            "accepted_count": sum(1 for m in members if m["status"] == "accepted"),
        })
    invites = db.execute(
        "SELECT m.*, d.name AS team_name, u.nickname AS owner_nick "
        "FROM developer_members m JOIN developers d ON d.id=m.developer_id "
        "JOIN users u ON u.id=d.owner_id "
        "WHERE m.user_id=? AND m.status='pending' ORDER BY m.id DESC",
        (g.user["id"],)).fetchall()
    individual = next((d for d in developers if d["kind"] == "individual"), None)
    candidates = _approved_personal_developers([g.user["id"]])
    return render_template("partner/team.html", teams=teams, invites=invites,
                           individual=individual, candidates=candidates,
                           status_labels=DEV_STATUS_LABELS)


@app.route("/partner/team/<int:did>/invite-member", methods=["POST"])
@login_required
def partner_team_invite_member(did):
    """团队拥有者邀请一名已通过管理员认证的个人开发者加入现有团队。"""
    db = get_db()
    team = db.execute(
        "SELECT * FROM developers WHERE id=? AND kind='team' AND owner_id=?",
        (did, g.user["id"])).fetchone()
    if team is None:
        abort(404)
    try:
        uid = int(request.form.get("member") or 0)
    except (TypeError, ValueError):
        uid = 0
    candidate = db.execute(
        "SELECT 1 FROM developers WHERE owner_id=? AND kind='individual' AND status='approved'",
        (uid,)).fetchone()
    if candidate is None:
        flash("只能邀请已通过管理员认证的个人开发者。", "error")
        return redirect(url_for("partner_team"))
    if db.execute(
            "SELECT 1 FROM developer_members WHERE developer_id=? AND user_id=? "
            "AND status IN ('accepted','pending')", (did, uid)).fetchone():
        flash("该开发者已在团队中或已收到邀请。", "info")
        return redirect(url_for("partner_team"))
    db.execute(
        "INSERT INTO developer_members (developer_id, user_id, role, status) "
        "VALUES (?,?, 'member', 'pending')", (did, uid))
    db.commit()
    flash("邀请已发出，对方在团队管理页接受后即成为成员。", "success")
    return redirect(url_for("partner_team"))


@app.route("/partner/team/<int:did>/invite/<int:mid>/<action>", methods=["POST"])
@login_required
def partner_team_invite_action(did, mid, action):
    """被邀请的成员接受 / 拒绝团队邀请。"""
    if action not in ("accept", "reject"):
        abort(404)
    db = get_db()
    row = db.execute(
        "SELECT * FROM developer_members WHERE id=? AND developer_id=? AND user_id=? AND status='pending'",
        (mid, did, g.user["id"])).fetchone()
    if row is None:
        abort(404)
    status = "accepted" if action == "accept" else "rejected"
    db.execute("UPDATE developer_members SET status=?, acted_at=datetime('now','localtime') WHERE id=?",
               (status, mid))
    db.commit()
    if action == "accept":
        _refresh_team_status(db, did)
        flash("已加入团队。", "success")
    else:
        flash("已拒绝该团队邀请。", "info")
    return redirect(url_for("partner_team"))


def _refresh_team_status(db, dev_id):
    """团队成员全部接受后团队才算可用；至少 2 名已接受成员。"""
    accepted = db.execute(
        "SELECT COUNT(*) FROM developer_members WHERE developer_id=? AND status='accepted'",
        (dev_id,)).fetchone()[0]
    pending = db.execute(
        "SELECT COUNT(*) FROM developer_members WHERE developer_id=? AND status='pending'",
        (dev_id,)).fetchone()[0]
    team = db.execute("SELECT * FROM developers WHERE id=? AND kind='team'", (dev_id,)).fetchone()
    if team is None:
        return
    # 全员接受且人数 >= 2 → 直接视为可用（团队创建时发起人已是个人开发者，成员均为已审核个人开发者）。
    if pending == 0 and accepted >= 2:
        db.execute("UPDATE developers SET status='approved', review_note='', "
                   "status_updated_at=datetime('now','localtime') WHERE id=?", (dev_id,))
        db.commit()
    elif pending == 0 and accepted < 2:
        db.execute("UPDATE developers SET status='rejected', review_note='团队成员不足 2 人，请重新邀请。', "
                   "status_updated_at=datetime('now','localtime') WHERE id=?", (dev_id,))
        db.commit()


@app.route("/partner/app/new", methods=["GET", "POST"])
@login_required
def partner_new_app():
    """处理请求 /partner/app/new。
    """
    developers = _user_developers(only_approved=True)
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        product_type = request.form.get("product_type") if request.form.get("product_type") in ("game", "software") else "game"
        dev_id = request.form.get("developer_id", type=int)
        dev = next((d for d in developers if d["id"] == dev_id), None)
        if len(name) < 2:
            flash("应用名称至少 2 个字。", "error")
            return render_template("partner/app_new.html", name=name, product_type=product_type, developers=developers, developer_id=dev_id)
        if not developers:
            flash("请先通过审核的开发者身份（个人开发者或团队），再创建应用。", "error")
            return render_template("partner/app_new.html", name=name, product_type=product_type, developers=developers, developer_id=dev_id)
        if dev is None:
            flash("请选择已通过审核的个人开发者或团队。", "error")
            return render_template("partner/app_new.html", name=name, product_type=product_type, developers=developers, developer_id=dev_id)
        future = (date.today() + timedelta(days=90)).isoformat()
        cur = get_db().execute(
            "INSERT INTO games (name, short_desc, about, developer, publisher, owner_id, developer_id, release_date, coming_soon, "
            "price_cents, discount, tags, hue, featured, positive, negative, sales, os, languages, features, min_req, rec_req, "
            "product_type, status, status_updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'draft',datetime('now','localtime'))",
            (name, "", "", dev["name"], dev["name"], g.user["id"], dev["id"], future, 1,
             0, 0, "", secrets.randbelow(360), 0, 0, 0, 0, "win", "简体中文", "单人", "{}", "{}", product_type))
        get_db().commit()
        flash("应用「{}」已创建，请完善商店页面。".format(name), "success")
        return redirect(url_for("partner_app_store", gid=cur.lastrowid))
    return render_template("partner/app_new.html", name="", product_type="game", developers=developers, developer_id=None)


# ---------------------------------------------------------------- 团队应用共享
@app.route("/partner/app/<int:gid>/share", methods=["GET", "POST"])
@login_required
def partner_app_share(gid):
    """把应用共享给其他已认证开发者：团队协作者可共同管理这一个应用。"""
    db = get_db()
    game = db.execute("SELECT id, name, owner_id FROM games WHERE id=?", (gid,)).fetchone()
    if game is None or game["owner_id"] != g.user["id"]:
        abort(404)
    if request.method == "POST":
        try:
            uid = int(request.form.get("member") or 0)
        except (TypeError, ValueError):
            uid = 0
        # 只能共享给已通过认证的开发者（个人开发者或团队成员）。
        candidate = db.execute(
            "SELECT 1 FROM developers WHERE owner_id=? AND status='approved'", (uid,)).fetchone()
        if uid == g.user["id"]:
            flash("不能把应用共享给自己。", "error")
        elif candidate is None:
            flash("只能共享给已通过管理员认证的开发者。", "error")
        else:
            db.execute(
                "INSERT INTO game_shares (game_id, user_id, role, status) VALUES (?,?, 'editor', 'accepted') "
                "ON CONFLICT(game_id, user_id) DO UPDATE SET status='accepted'",
                (gid, uid))
            db.commit()
            flash("应用已共享给该开发者，对方现在可以共同管理此应用。", "success")
        return redirect(url_for("partner_app_share", gid=gid))
    shares = db.execute(
        "SELECT s.*, u.nickname, u.username FROM game_shares s JOIN users u ON u.id=s.user_id "
        "WHERE s.game_id=? ORDER BY s.id", (gid,)).fetchall()
    # 可共享的候选：已认证、且尚未共享、不是自己的开发者。
    candidates = db.execute(
        "SELECT DISTINCT u.id, u.nickname, u.username FROM developers d JOIN users u ON u.id=d.owner_id "
        "WHERE d.status='approved' AND u.id!=? "
        "AND u.id NOT IN (SELECT user_id FROM game_shares WHERE game_id=?) "
        "ORDER BY u.nickname COLLATE NOCASE", (g.user["id"], gid)).fetchall()
    return render_template("partner/app_share.html", game=game, shares=shares, candidates=candidates)


@app.route("/partner/app/<int:gid>/share/<int:uid>/remove", methods=["POST"])
@login_required
def partner_app_share_remove(gid, uid):
    """撤销某个开发者对应用的共享访问权限。"""
    db = get_db()
    game = db.execute("SELECT owner_id FROM games WHERE id=?", (gid,)).fetchone()
    if game is None or game["owner_id"] != g.user["id"]:
        abort(404)
    db.execute("DELETE FROM game_shares WHERE game_id=? AND user_id=?", (gid, uid))
    db.commit()
    flash("已撤销该开发者的应用共享权限。", "success")
    return redirect(url_for("partner_app_share", gid=gid))


@app.route("/partner/app/<int:gid>")
@login_required
def partner_app_overview(gid):
    """处理请求 /partner/app/<int:gid>。
    """
    gm = get_owned_game(gid)
    db = get_db()
    builds = db.execute("SELECT * FROM builds WHERE game_id=? ORDER BY id DESC LIMIT 5", (gid,)).fetchall()
    key_count = db.execute("SELECT COUNT(*) FROM steam_keys WHERE game_id=?", (gid,)).fetchone()[0]
    return render_template("partner/app_overview.html", game=gm, builds=builds, key_count=key_count)


@app.route("/partner/app/<int:gid>/store", methods=["GET", "POST"])
@login_required
def partner_app_store(gid):
    """处理请求 /partner/app/<int:gid>/store。
    """
    gm = get_owned_game(gid)
    if request.method == "POST":
        if _save_store_fields(gid):
            return redirect(url_for("partner_app_store", gid=gid))
    return render_template("partner/app_store.html", game=gm, media=_media_bundle(gid),
                           submit_missing=_submit_review_missing(gid))


def _submit_review_missing(gid):
    """提交上架审核前必须齐备的项目；返回缺项描述列表。"""
    db = get_db()
    gm = get_game(gid)
    missing = []
    if not (gm["name"] or "").strip() or len((gm["name"] or "").strip()) < 2:
        missing.append("应用名称")
    if not (gm["short_desc"] or "").strip():
        missing.append("简短介绍")
    bundle = _media_bundle(gid)
    if bundle["icon"] is None:
        missing.append("应用图标")
    if bundle["store"] is None:
        missing.append("商店首页图")
    if bundle["home"] is None:
        missing.append("首页宣传图")
    if bundle["library"] is None:
        missing.append("客户端库图")
    if not bundle["shots"]:
        missing.append("至少 1 张实机截图")
    if bundle["logo"] is None and not (gm["logo_text"] or "").strip():
        missing.append("游戏 Logo（图片或文字）")
    has_build = db.execute(
        "SELECT 1 FROM builds WHERE game_id=? AND stored_name!='' AND "
        "(branch='default' AND status='published' OR id=?) LIMIT 1",
        (gid, gm.get("current_build_id") or -1)).fetchone()
    if has_build is None:
        missing.append("至少 1 个已发布的文件包")
    dev = db.execute("SELECT status FROM developers WHERE id=?", (gm.get("developer_id") or -1,)).fetchone()
    if dev is None or dev["status"] != "approved":
        missing.append("发行开发者身份需通过审核")
    return missing


@app.route("/partner/app/<int:gid>/store/current-build", methods=["POST"])
@login_required
def partner_app_current_build(gid):
    """兼容入口：设置商店当前版本的操作已迁移到「版本管理」页。"""
    return redirect(url_for("partner_app_builds", gid=gid))


@app.route("/media/<int:gid>/<stored>")
def serve_media(gid, stored):
    """处理请求 /media/<int:gid>/<stored>。
    """
    if "/" in stored or "\\" in stored or ".." in stored:
        abort(404)
    row = get_db().execute(
        "SELECT * FROM game_media WHERE game_id=? AND stored_name=?", (gid, stored)).fetchone()
    if row is None:
        abort(404)
    path = os.path.join(MEDIA_ROOT, str(gid), stored)
    if not os.path.isfile(path):
        abort(404)
    return _media_response(path, stored)


def _save_logo_fields(gid, quiet=False):
    """保存游戏 Logo 的显示方式、文字、大小与位置（百分比）。quiet=True 供自动保存使用。"""
    mode = request.form.get("logo_mode")
    if mode not in ("text", "image"):
        mode = "text"
    text = (request.form.get("logo_text") or "").strip()[:60]

    def clamp(value, low, high, fallback):
        """Clamp。
        """
        try:
            value = int(value)
        except (TypeError, ValueError):
            return fallback
        return max(low, min(high, value))

    size = clamp(request.form.get("logo_size"), 10, 100, 40)
    x = clamp(request.form.get("logo_x"), 0, 100, 6)
    y = clamp(request.form.get("logo_y"), 0, 100, 55)
    db = get_db()
    has_image = db.execute(
        "SELECT 1 FROM game_media WHERE game_id=? AND kind='logo' LIMIT 1", (gid,)).fetchone() is not None
    if mode == "image" and not has_image:
        mode = "text"
        if not quiet:
            flash("还没有上传 Logo 图片，已切换为文字 Logo。", "info")
    db.execute("UPDATE games SET logo_mode=?, logo_text=?, logo_size=?, logo_x=?, logo_y=? WHERE id=?",
               (mode, text, size, x, y, gid))
    db.commit()
    _write_app_settings(gid)
    return True


@app.route("/partner/app/<int:gid>/logo", methods=["POST"])
@login_required
def partner_app_logo(gid):
    """处理请求 /partner/app/<int:gid>/logo。
    """
    get_owned_game(gid)
    _save_logo_fields(gid)
    flash("Logo 设置已保存。", "success")
    return redirect(url_for("partner_app_store", gid=gid))


@app.route("/partner/app/<int:gid>/media", methods=["POST"])
@login_required
def partner_app_media(gid):
    """处理请求 /partner/app/<int:gid>/media。
    """
    get_owned_game(gid)
    kind = request.form.get("kind") or ""
    if kind not in ("home", "store", "shot", "video", "icon", "logo", "library"):
        abort(400)
    if _save_media_upload(gid, kind, request.files.get("file")):
        labels = {"home": "首页宣传图", "store": "商店首页图", "shot": "实际截图", "video": "宣传视频",
                  "icon": "应用图标", "logo": "游戏 Logo", "library": "客户端库图"}
        flash("已上传{}。".format(labels[kind]), "success")
    return redirect(url_for("partner_app_store", gid=gid))


@app.route("/partner/app/<int:gid>/media/<int:mid>/delete", methods=["POST"])
@login_required
def partner_app_media_delete(gid, mid):
    """处理请求 /partner/app/<int:gid>/media/<int:mid>/delete。
    """
    get_owned_game(gid)
    db = get_db()
    row = db.execute("SELECT * FROM game_media WHERE id=? AND game_id=?", (mid, gid)).fetchone()
    if row is None:
        abort(404)
    path = os.path.join(MEDIA_ROOT, str(gid), row["stored_name"])
    if os.path.isfile(path):
        os.remove(path)
    db.execute("DELETE FROM game_media WHERE id=?", (mid,))
    db.commit()
    flash("已移除素材。", "success")
    return redirect(url_for("partner_app_store", gid=gid))


def _media_preview_url(gid, kind, row):
    """上传成功后给前端回显的预览地址（带版本号绕过缓存）。"""
    mid = row["id"]
    if kind == "icon":
        return url_for("game_icon", gid=gid) + "?m={}".format(mid)
    if kind == "home":
        return url_for("game_art", gid=gid, kind="main") + "?m={}".format(mid)
    if kind == "store":
        return url_for("game_art", gid=gid, kind="header") + "?m={}".format(mid)
    if kind == "library":
        return url_for("game_art", gid=gid, kind="library") + "?m={}".format(mid)
    return url_for("serve_media", gid=gid, stored=row["stored_name"]) + "?m={}".format(mid)


@app.route("/partner/app/<int:gid>/media/upload-json", methods=["POST"])
@login_required
def partner_app_media_upload_json(gid):
    """选择文件即自动上传，返回 JSON 供前端局部回显（配合 XHR 进度条）。"""
    get_owned_game(gid)
    kind = request.form.get("kind") or ""
    if kind not in ("home", "store", "shot", "video", "icon", "logo", "library"):
        return jsonify(ok=False, error="无效的类型。"), 400
    if not _save_media_upload(gid, kind, request.files.get("file")):
        errors = [m for c, m in get_flashed_messages(with_categories=True) if c == "error"]
        return jsonify(ok=False, error=errors[-1] if errors else "上传失败，请重试。"), 400
    db = get_db()
    row = db.execute(
        "SELECT * FROM game_media WHERE game_id=? AND kind=? ORDER BY id DESC LIMIT 1",
        (gid, kind)).fetchone()
    return jsonify(ok=True, kind=kind, mid=row["id"],
                   filename=row["filename"], url=_media_preview_url(gid, kind, row))


@app.route("/partner/app/<int:gid>/media/<int:mid>/delete-json", methods=["POST"])
@login_required
def partner_app_media_delete_json(gid, mid):
    """处理请求 /partner/app/<int:gid>/media/<int:mid>/delete-json。
    """
    get_owned_game(gid)
    db = get_db()
    row = db.execute("SELECT * FROM game_media WHERE id=? AND game_id=?", (mid, gid)).fetchone()
    if row is None:
        return jsonify(ok=False, error="素材不存在。"), 404
    path = os.path.join(MEDIA_ROOT, str(gid), row["stored_name"])
    if os.path.isfile(path):
        os.remove(path)
    db.execute("DELETE FROM game_media WHERE id=?", (mid,))
    db.commit()
    return jsonify(ok=True, mid=mid)


@app.route("/partner/app/<int:gid>/autosave", methods=["POST"])
@login_required
def partner_app_autosave(gid):
    """开发者界面「更改即保存」：保存商店字段与 Logo 设置，返回 JSON，不弹提示。"""
    get_owned_game(gid)
    scope = request.form.get("_scope") or "store"
    if scope == "logo":
        _save_logo_fields(gid, quiet=True)
    elif scope == "store":
        if not _save_store_fields(gid, quiet=True):
            return jsonify(ok=False, error="名称至少 2 个字。"), 400
    else:
        return jsonify(ok=False, error="无效的范围。"), 400
    return jsonify(ok=True, saved_at=datetime.now().strftime("%H:%M:%S"))


@app.route("/partner/app/<int:gid>/pricing", methods=["GET", "POST"])
@login_required
def partner_app_pricing(gid):
    """处理请求 /partner/app/<int:gid>/pricing。
    """
    gm = get_owned_game(gid)
    if request.method == "POST":
        price = max(0, request.form.get("price", type=int) or 0)
        discount = min(90, max(0, request.form.get("discount", type=int) or 0))
        get_db().execute("UPDATE games SET price_cents=?, discount=? WHERE id=?", (price, discount, gid))
        get_db().commit()
        flash("定价已更新。", "success")
        return redirect(url_for("partner_app_pricing", gid=gid))
    return render_template("partner/app_pricing.html", game=gm)


@app.route("/partner/app/<int:gid>/reports")
@login_required
def partner_app_reports(gid):
    """处理请求 /partner/app/<int:gid>/reports。
    """
    gm = get_owned_game(gid)
    rng = random.Random(gid * 1000 + 7)
    days, units = [], []
    for i in range(29, -1, -1):
        d = date.today() - timedelta(days=i)
        days.append(d.strftime("%m-%d"))
        units.append(rng.randint(0, 60) if not gm["coming_soon"] else 0)
    revenue = [u * gm["final_cents"] for u in units]
    peak = max(units) or 1
    return render_template("partner/app_reports.html", game=gm, days=days, units=units, revenue=revenue,
                           peak=peak, total_units=sum(units), total_revenue=sum(revenue))


@app.route("/partner/app/<int:gid>/analytics")
@login_required
def partner_app_analytics(gid):
    """数据看板：以真实库数据呈现关键指标与近 30 天趋势。"""
    gm = get_owned_game(gid)
    db = get_db()
    owners = db.execute("SELECT COUNT(*) FROM library WHERE game_id=?", (gid,)).fetchone()[0]
    wish_count = db.execute("SELECT COUNT(*) FROM wishlist WHERE game_id=?", (gid,)).fetchone()[0]
    review_rows = db.execute("SELECT recommended, helpful, created_at FROM reviews WHERE game_id=?", (gid,)).fetchall()
    total_reviews = len(review_rows)
    positive = sum(1 for r in review_rows if r["recommended"])
    good_rate = round(positive / total_reviews * 100) if total_reviews else 0
    keys_total = db.execute("SELECT COUNT(*) FROM steam_keys WHERE game_id=?", (gid,)).fetchone()[0]
    keys_used = db.execute("SELECT COUNT(*) FROM steam_keys WHERE game_id=? AND status='used'", (gid,)).fetchone()[0]
    saves_count = db.execute("SELECT COUNT(*) FROM cloud_saves WHERE game_id=?", (gid,)).fetchone()[0]
    # 近 30 天每日新增拥有者
    days, owners_series, review_series = [], [], []
    for i in range(29, -1, -1):
        d = date.today() - timedelta(days=i)
        ds = d.isoformat()
        days.append(d.strftime("%m-%d"))
        owners_series.append(db.execute(
            "SELECT COUNT(*) FROM library WHERE game_id=? AND substr(purchased_at,1,10)=?", (gid, ds)).fetchone()[0])
        review_series.append(db.execute(
            "SELECT COUNT(*) FROM reviews WHERE game_id=? AND substr(created_at,1,10)=?", (gid, ds)).fetchone()[0])
    peak = max(owners_series + [1])
    return render_template("partner/app_analytics.html", game=gm,
                           owners=owners, wish_count=wish_count, total_reviews=total_reviews,
                           good_rate=good_rate, keys_total=keys_total, keys_used=keys_used,
                           saves_count=saves_count, days=days, owners_series=owners_series,
                           review_series=review_series, peak=peak)


@app.route("/partner/app/<int:gid>/reviews", methods=["GET", "POST"])
@login_required
def partner_app_reviews(gid):
    """评测与玩家反馈：查看玩家评测，开发者回复。"""
    gm = get_owned_game(gid)
    db = get_db()
    if request.method == "POST":
        rid = request.form.get("rid", type=int)
        action = request.form.get("action") or "reply"
        row = db.execute("SELECT id FROM reviews WHERE id=? AND game_id=?", (rid, gid)).fetchone()
        if row is None:
            abort(404)
        if action == "delete_reply":
            db.execute("UPDATE reviews SET developer_reply='', replied_at='' WHERE id=?", (rid,))
            db.commit()
            flash("已删除回复。", "success")
        else:
            reply = (request.form.get("reply") or "").strip()[:1000]
            if not reply:
                flash("回复内容不能为空。", "error")
            else:
                db.execute(
                    "UPDATE reviews SET developer_reply=?, replied_at=datetime('now','localtime') WHERE id=?",
                    (reply, rid))
                db.commit()
                flash("回复已发布。", "success")
        return redirect(url_for("partner_app_reviews", gid=gid))
    rows = db.execute(
        "SELECT r.*, u.username, u.nickname FROM reviews r JOIN users u ON u.id=r.user_id "
        "WHERE r.game_id=? ORDER BY r.created_at DESC", (gid,)).fetchall()
    return render_template("partner/app_reviews.html", game=gm, reviews=rows)


@app.route("/partner/app/<int:gid>/announcements", methods=["GET", "POST"])
@login_required
def partner_app_announcements(gid):
    """公告与运营：开发者发布游戏公告/更新说明。"""
    gm = get_owned_game(gid)
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action") or "create"
        aid = request.form.get("aid", type=int)
        if action == "delete" and aid:
            db.execute("DELETE FROM developer_announcements WHERE id=? AND game_id=?", (aid, gid))
            db.commit()
            flash("公告已删除。", "success")
        elif action == "toggle" and aid:
            db.execute(
                "UPDATE developer_announcements SET is_published=1-is_published WHERE id=? AND game_id=?",
                (aid, gid))
            db.commit()
            flash("公告状态已更新。", "success")
        else:
            title = (request.form.get("title") or "").strip()[:120]
            body = (request.form.get("body") or "").strip()[:4000]
            kind = request.form.get("kind") or "update"
            if kind not in ("update", "notice", "event"):
                kind = "update"
            if not title:
                flash("请填写公告标题。", "error")
            else:
                pub = "datetime('now','localtime')" if request.form.get("publish_now") else "''"
                db.execute(
                    "INSERT INTO developer_announcements (game_id, developer_id, title, body, kind, is_published, published_at) "
                    "VALUES (?,?,?,?,?,?,{})".format(pub),
                    (gid, g.user["id"], title, body, kind, 1 if request.form.get("publish_now") else 0))
                db.commit()
                flash("公告已创建。", "success")
        return redirect(url_for("partner_app_announcements", gid=gid))
    rows = db.execute(
        "SELECT * FROM developer_announcements WHERE game_id=? ORDER BY id DESC", (gid,)).fetchall()
    return render_template("partner/app_announcements.html", game=gm, announcements=rows)


def _build_path(build):
    """内部辅助函数：build path。
    """
    if not build or not build["stored_name"]:
        return None
    path = os.path.join(UPLOAD_ROOT, str(build["game_id"]), build["stored_name"])
    return path if os.path.isfile(path) else None


def _parse_byte_range(header, size):
    """解析单个 bytes 范围。没有 Range 头时返回 None；范围无效时抛出 ValueError。"""
    if not header:
        return None
    if not header.startswith("bytes=") or "," in header:
        raise ValueError("range")
    spec = header[6:].strip()
    if not spec or spec.startswith("-") or "-" not in spec:
        raise ValueError("range")
    start_s, end_s = spec.split("-", 1)
    try:
        start = int(start_s)
        end = int(end_s) if end_s else size - 1
    except ValueError:
        raise ValueError("range")
    if start < 0 or end < start or start >= size:
        raise ValueError("range")
    return start, min(end, size - 1)


def _safe_download_name(filename, fallback="download"):
    """生成 Flask 1.1 / Werkzeug 0.15 也能安全发送的下载文件名。

    返回 (ASCII 回退名, Content-Disposition 头)。非 ASCII（中文）用 RFC 5987 的 filename* 传递，
    避免 Werkzeug 0.15 在写响应头时因为 latin-1 编码报错。
    """
    raw = (filename or fallback).replace('"', "").replace("\r", "").replace("\n", "")
    if not raw:
        raw = fallback
    ascii_name = "".join(
        ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in raw).strip("_")
    if not ascii_name or ascii_name.startswith(".") or ascii_name in (".", ".."):
        ext = os.path.splitext(raw)[1]
        ext = "".join(ch for ch in ext if 32 <= ord(ch) < 127 and ch not in '"\\')
        ascii_name = fallback + (ext if ext.startswith(".") else "")
    disp = 'attachment; filename="{}"; filename*=UTF-8\'\'{}'.format(ascii_name, quote(raw, safe=""))
    return ascii_name, disp


def _send_file_path(path, filename, build_id=None):
    """内部辅助函数：send file path。
    """
    size = os.path.getsize(path)
    ascii_name, disposition = _safe_download_name(filename, "download")
    try:
        byte_range = _parse_byte_range(request.headers.get("Range"), size)
    except ValueError:
        resp = Response(status=416)
        resp.headers["Content-Range"] = "bytes */{}".format(size)
        resp.headers["Accept-Ranges"] = "bytes"
        return resp
    if byte_range is None:
        try:
            resp = send_file(path, as_attachment=True, download_name=ascii_name, conditional=False)
        except TypeError:  # Flask 1.x 兼容
            resp = send_file(path, as_attachment=True, attachment_filename=ascii_name, conditional=False)
        resp.headers["Content-Disposition"] = disposition
        resp.headers["Accept-Ranges"] = "bytes"
        if build_id is not None:
            resp.headers["X-YQZX-Build"] = str(build_id)
        return resp
    start, end = byte_range
    length = end - start + 1

    def generate():
        """Generate。
        """
        with open(path, "rb") as handle:
            handle.seek(start)
            left = length
            while left:
                chunk = handle.read(min(65536, left))
                if not chunk:
                    break
                left -= len(chunk)
                yield chunk

    resp = Response(generate(), status=206, mimetype="application/octet-stream")
    resp.headers["Content-Range"] = "bytes {}-{}/{}".format(start, end, size)
    resp.headers["Content-Length"] = str(length)
    resp.headers["Accept-Ranges"] = "bytes"
    resp.headers["Content-Disposition"] = disposition
    if build_id is not None:
        resp.headers["X-YQZX-Build"] = str(build_id)
    return resp


def _send_build(build):
    """内部辅助函数：send build。
    """
    path = _build_path(build)
    if path is None:
        abort(404)
    return _send_file_path(path, build["filename"], build["id"])


EXEC_EXTS = (".exe", ".bat", ".cmd")


def _normalize_launch_path(value):
    """内部辅助函数：normalize launch path。
    """
    raw = (value or "").strip()
    if raw.startswith(("/", "\\")) or (len(raw) > 1 and raw[1] == ":"):
        return ""
    text = raw.replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    text = text.lstrip("/")
    if not text or "\x00" in text or ".." in text.split("/"):
        return ""
    return text[:200]


def _inspect_zip_package(path, launch_exe):
    """上传校验：返回错误信息；None 表示通过。"""
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        return "文件包不是有效的 zip。"
    try:
        names = []
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            parts = name.split("/")
            if name.startswith("/") or ".." in parts or (len(name) > 1 and name[1] == ":"):
                return "zip 里包含不安全的路径：{}".format(info.filename)
            names.append(name)
        target = launch_exe.lower()
        if target in [name.lower() for name in names]:
            return None
        base = target.rsplit("/", 1)[-1]
        hints = [name for name in names if name.lower() == base or name.lower().endswith("/" + base)][:4]
        message = "压缩包里找不到启动程序 {}。".format(launch_exe)
        if hints:
            message += " 找到这些同名文件：" + "、".join(hints)
        else:
            message += " 请填写压缩包内相对于根目录的路径，例如 game.exe 或 bin/game.exe。"
        return message
    finally:
        archive.close()


@app.route("/partner/app/<int:gid>/builds", methods=["GET", "POST"])
@login_required
def partner_app_builds(gid):
    """处理请求 /partner/app/<int:gid>/builds。
    """
    gm = get_owned_game(gid)
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action") or "upload"
        bid = request.form.get("bid", type=int)
        if action in ("publish", "draft") and bid:
            row = db.execute("SELECT id FROM builds WHERE id=? AND game_id=?", (bid, gid)).fetchone()
            if row is None:
                abort(404)
            db.execute("UPDATE builds SET status=? WHERE id=?", ("published" if action == "publish" else "draft", bid))
            db.commit()
            _write_app_settings(gid)
            flash("版本状态已更新。", "success")
            return redirect(url_for("partner_app_builds", gid=gid))
        if action == "current" and bid:
            row = db.execute("SELECT * FROM builds WHERE id=? AND game_id=? AND stored_name!=''",
                             (bid, gid)).fetchone()
            if row is None:
                abort(404)
            db.execute("UPDATE builds SET branch='default', status='published' WHERE id=?", (bid,))
            db.execute("UPDATE games SET current_build_id=? WHERE id=?", (bid, gid))
            db.commit()
            _write_app_settings(gid)
            flash("已把版本 {} 设为商店在用。".format(row["version"]), "success")
            return redirect(url_for("partner_app_builds", gid=gid))
        if action == "rollout" and bid:
            row = db.execute("SELECT * FROM builds WHERE id=? AND game_id=?", (bid, gid)).fetchone()
            if row is None:
                abort(404)
            percent = min(100, max(1, request.form.get("rollout_percent", type=int) or 100))
            db.execute("UPDATE builds SET rollout_percent=? WHERE id=?", (percent, bid))
            db.commit()
            flash("版本 {} 的灰度比例已设为 {}%。".format(row["version"], percent), "success")
            return redirect(url_for("partner_app_builds", gid=gid))
        if action == "notes" and bid:
            row = db.execute("SELECT * FROM builds WHERE id=? AND game_id=?", (bid, gid)).fetchone()
            if row is None:
                abort(404)
            notes = (request.form.get("notes") or "").strip()[:500]
            db.execute("UPDATE builds SET notes=? WHERE id=?", (notes, bid))
            db.commit()
            _write_app_settings(gid)
            flash("版本 {} 的更新说明已保存。".format(row["version"]), "success")
            return redirect(url_for("partner_app_builds", gid=gid))
        if action == "current-clear":
            db.execute("UPDATE games SET current_build_id=NULL WHERE id=?", (gid,))
            db.commit()
            _write_app_settings(gid)
            flash("已取消指定版本，商店将使用最新的已发布版本。", "success")
            return redirect(url_for("partner_app_builds", gid=gid))
        if action == "delete" and bid:
            row = db.execute("SELECT * FROM builds WHERE id=? AND game_id=?", (bid, gid)).fetchone()
            if row is None:
                abort(404)
            stored = row["stored_name"] if "stored_name" in row.keys() else ""
            if stored:
                path = os.path.join(UPLOAD_ROOT, str(gid), stored)
                if os.path.isfile(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
            db.execute("DELETE FROM builds WHERE id=?", (bid,))
            db.execute("UPDATE games SET current_build_id=NULL WHERE id=? AND current_build_id=?", (gid, bid))
            db.commit()
            _write_app_settings(gid)
            flash("版本 {} 已删除。".format(row["version"]), "success")
            return redirect(url_for("partner_app_builds", gid=gid))
        wants_json = request.headers.get("X-Requested-With") == "XMLHttpRequest"

        def upload_fail(message):
            """Upload fail。
            """
            if wants_json:
                return jsonify(ok=False, error=message), 400
            flash(message, "error")
            return redirect(url_for("partner_app_builds", gid=gid))

        version = (request.form.get("version") or "").strip()
        branch = request.form.get("branch") or "default"
        if branch not in ("default", "beta", "internal"):
            branch = "default"
        storage = request.files.get("package")
        if not version:
            return upload_fail("请填写版本号。")
        if storage is None or not storage.filename:
            return upload_fail("请选择要上传的文件包。")
        ext = os.path.splitext(storage.filename)[1].lower()
        if ext not in BUILD_EXTS:
            return upload_fail("只接受 zip、7z、pak、bin、json、txt、exe、msi、bat、cmd。")
        size_hint = getattr(storage, "content_length", None)
        if size_hint and size_hint > BUILD_MAX_BYTES:
            return upload_fail("文件包不能超过 2GB。")
        method = request.form.get("install_method") or "archive"
        if method not in ("archive", "installer", "other"):
            method = "archive"
        installer_args = (request.form.get("installer_args") or "").strip()[:300]
        launch_exe = _normalize_launch_path(request.form.get("launch_exe"))
        settings = ensure_sdk(db, gid)
        save_dir = (settings["save_dir"] or "").strip() if "save_dir" in settings.keys() else ""
        game_row = db.execute("SELECT product_type FROM games WHERE id=?", (gid,)).fetchone()
        is_game = (game_row["product_type"] if game_row else "game") != "software"
        if not launch_exe:
            return upload_fail("请填写本版本的启动程序，例如 game.exe 或 bin/game.exe。")
        if not launch_exe.lower().endswith(EXEC_EXTS):
            return upload_fail("启动程序需要以 .exe/.bat/.cmd 结尾。")
        if is_game and not save_dir:
            return upload_fail("请先在 yqzxhubwork 页面填写存档位置，再上传文件包。")
        if "\x00" in save_dir or ".." in save_dir.replace("\\", "/").split("/"):
            return upload_fail("yqzxhubwork 里的存档位置不合法。")
        if method == "archive" and ext != ".zip":
            return upload_fail("当前版本选择的安装类型是「压缩包直接解压」，请上传 zip，或修改本版本的安装类型。")
        if method == "installer" and ext not in (".exe", ".msi", ".bat", ".cmd"):
            return upload_fail("当前版本选择的安装类型是「可执行程序静默安装」，请上传 .exe、.msi、.bat 或 .cmd，或修改本版本的安装类型。")
        if method == "installer" and not installer_args:
            return upload_fail("静默安装需要在本次上传填写安装参数，例如 /S /D={install_dir}。")
        stem = secure_filename(os.path.splitext(storage.filename)[0]) or "build"
        filename = stem + ext
        stored = secrets.token_hex(8) + "_" + filename
        folder = os.path.join(UPLOAD_ROOT, str(gid))
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, stored)
        storage.save(dest)
        size = os.path.getsize(dest)
        if size > BUILD_MAX_BYTES:
            try:
                os.remove(dest)
            except OSError:
                pass
            return upload_fail("文件包不能超过 2GB。")
        note = ""
        if method == "archive":
            problem = _inspect_zip_package(dest, launch_exe)
            if problem:
                try:
                    os.remove(dest)
                except OSError:
                    pass
                return upload_fail(problem)
        else:
            note = " 当前安装类型不会自动校验包内可执行文件，请确认启动路径和安装参数。"
        status = "draft" if branch == "internal" else "published"
        rollout = request.form.get("rollout_percent", type=int)
        if rollout is None:
            rollout = 100
        rollout = min(100, max(1, rollout))
        upload_notes = (request.form.get("notes") or "").strip()[:500]
        cur = db.execute(
            "INSERT INTO builds (game_id, version, branch, notes, status, filename, filesize, stored_name, install_method, installer_args, launch_exe, rollout_percent) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (gid, version, branch, upload_notes, status, filename, size, stored, method, installer_args, launch_exe, rollout))
        build_id = cur.lastrowid
        db.commit()
        _write_app_settings(gid)
        if wants_json:
            return jsonify(ok=True, build_id=build_id, version=version, note=note)
        flash("版本 {} 已上传。{}".format(version, note), "success")
        return redirect(url_for("partner_app_builds", gid=gid))
    branch_filter = request.args.get("branch") or ""
    status_filter = request.args.get("status") or ""
    where = ["game_id=?"]
    params = [gid]
    if branch_filter in ("default", "beta", "internal"):
        where.append("branch=?")
        params.append(branch_filter)
    if status_filter in ("published", "draft"):
        where.append("status=?")
        params.append(status_filter)
    builds = db.execute(
        "SELECT * FROM builds WHERE {} ORDER BY id DESC".format(" AND ".join(where)), params).fetchall()
    all_builds = db.execute("SELECT * FROM builds WHERE game_id=? ORDER BY id DESC", (gid,)).fetchall()
    default_pkgs = [b for b in all_builds if b["branch"] == "default" and b["status"] == "published"]
    latest_version = default_pkgs[0]["version"] if default_pkgs else (all_builds[0]["version"] if all_builds else "")
    total_size = sum((b["filesize"] or 0) for b in all_builds)
    cur = current_build_row(db, gid)
    _write_app_settings(gid)
    settings = ensure_sdk(db, gid)
    method_labels = dict(INSTALL_METHODS)
    if builds and "install_method" in builds[0].keys():
        default_method = builds[0]["install_method"] or "archive"
        default_installer_args = builds[0]["installer_args"] or ""
    else:
        default_method = settings["install_method"] or "archive"
        default_installer_args = (settings["installer_args"] or "") if "installer_args" in settings.keys() else ""
    if default_method not in method_labels:
        default_method = "archive"
    if builds and "launch_exe" in builds[0].keys():
        default_launch_exe = builds[0]["launch_exe"] or ""
    else:
        default_launch_exe = (settings["launch_exe"] or "") if settings else ""
    if not default_launch_exe:
        default_launch_exe = "game.exe"
    return render_template("partner/app_builds.html", game=gm, builds=builds,
                           latest_version=latest_version, total_size=total_size,
                           settings=settings, methods=INSTALL_METHODS, method_labels=method_labels,
                           default_method=default_method, default_installer_args=default_installer_args,
                           default_launch_exe=default_launch_exe,
                           current_build_id=(cur["id"] if cur else None),
                           branch_filter=branch_filter, status_filter=status_filter,
                           published_count=sum(1 for b in all_builds if b["status"] == "published"),
                           total_count=len(all_builds))


@app.route("/partner/app/<int:gid>/submit-review", methods=["POST"])
@login_required
def partner_app_submit_review(gid):
    """开发者提交上架审核。"""
    gm = get_owned_game(gid)
    db = get_db()
    if gm["status"] == "pending":
        flash("已经提交审核，请等待管理员处理。", "info")
    elif gm["status"] == "approved":
        flash("应用已经上架，不需要再次提交。", "info")
    else:
        missing = _submit_review_missing(gid)
        if missing:
            flash("还缺：{}。补齐后才能提交审核。".format("、".join(missing)), "error")
        else:
            db.execute("UPDATE games SET status='pending', review_note='', "
                       "status_updated_at=datetime('now','localtime') WHERE id=?", (gid,))
            db.commit()
            _write_app_settings(gid)
            flash("已提交审核，请等待管理员处理。", "success")
    return redirect(url_for("partner_app_store", gid=gid))


@app.route("/partner/app/<int:gid>/builds/upload", methods=["POST"])
@login_required
def partner_app_build_upload(gid):
    """专用上传入口：上传/发布/删除都走这一条 POST 路由，避免前端 URL 解析歧义。"""
    return partner_app_builds(gid)


@app.route("/partner/app/<int:gid>/settings.json")
@login_required
def partner_app_settings(gid):
    """下载/查看由文件包与商店信息生成的 settings.json。"""
    get_owned_game(gid)
    path = _write_app_settings(gid)
    if not path or not os.path.isfile(path):
        abort(404)
    with open(path, "rb") as fh:
        data = fh.read()
    resp = Response(data, mimetype="application/json")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Content-Disposition"] = 'inline; filename="settings.json"'
    return resp


@app.route("/partner/app/<int:gid>/builds/<int:bid>/download")
@login_required
def partner_build_download(gid, bid):
    """处理请求 /partner/app/<int:gid>/builds/<int:bid>/download。
    """
    get_owned_game(gid)
    build = get_db().execute("SELECT * FROM builds WHERE id=? AND game_id=?", (bid, gid)).fetchone()
    if build is None:
        abort(404)
    return _send_build(build)


@app.route("/app/<int:gid>/download")
@login_required
def store_download(gid):
    """网页直接下载：下载当前上架版本的文件包（免费游戏首次下载自动加入库）。"""
    gm = get_game(gid)
    if gm.get("status") != "approved":
        abort(404)
    if gm["coming_soon"]:
        flash("《{}》尚未发行，暂时不能下载。".format(gm["name"]), "info")
        return redirect(url_for("game_page", gid=gid))
    db = get_db()
    owned = db.execute("SELECT 1 FROM library WHERE user_id=? AND game_id=?",
                       (g.user["id"], gid)).fetchone()
    if owned is None:
        db.execute("INSERT OR IGNORE INTO library (user_id, game_id) VALUES (?,?)", (g.user["id"], gid))
        db.execute("UPDATE games SET sales=sales+1 WHERE id=?", (gid,))
        db.commit()
        flash("已将《{}》加入你的库。".format(gm["name"]), "success")
    build = current_build_row(db, gid)
    if build is None:
        flash("该游戏还没有可下载的文件包。", "info")
        return redirect(url_for("game_page", gid=gid))
    return _send_build(build)


@app.route("/client/download")
def client_download():
    """下载 YQZX 客户端安装包。"""
    path = os.path.join(BASE_DIR, "client", "dist", "YQZX-client-win7.zip")
    if not os.path.isfile(path):
        flash("客户端安装包尚未准备好，请联系管理员。", "info")
        return redirect(url_for("index"))
    return _send_file_path(path, "YQZX-client-win7.zip")


@app.route("/library/<int:gid>/download")
@login_required
def library_download(gid):
    """处理请求 /library/<int:gid>/download：受网页下载权限开关控制。"""
    if not permission_enabled("web_download"):
        flash("管理员已关闭网页下载功能，请使用客户端获取应用。", "info")
        return redirect(url_for("library"))
    if gid not in owned_ids():
        abort(403)
    db = get_db()
    build = current_build_row(db, gid)
    if build is None:
        flash("这款游戏还没有可下载的默认分支构建。", "info")
        return redirect(url_for("library"))
    # 游戏被下载：给开发者一次性奖励点数与经验（按 下载者+游戏 去重，防止刷分）。
    _reward_download(db, gid, g.user["id"])
    return _send_build(build)


def _reward_download(db, gid, downloader_id):
    """应用被下载时给开发者发放一次性点数/经验奖励，每个用户每个应用仅计一次。"""
    game = db.execute("SELECT owner_id, developer_id FROM games WHERE id=?", (gid,)).fetchone()
    if game is None:
        return
    dev_id = game["owner_id"]
    if not dev_id or dev_id == downloader_id:
        return
    reason = "应用下载奖励:{}:{}".format(gid, downloader_id)
    if db.execute("SELECT 1 FROM point_log WHERE user_id=? AND reason=?", (dev_id, reason)).fetchone():
        return
    rules = points_rules()
    add_points(db, dev_id, rules["download_dev"], reason)
    add_exp(db, dev_id, rules["exp_download_dev"], "应用被下载")
    db.commit()


@app.route("/partner/app/<int:gid>/promotion", methods=["GET", "POST"])
@login_required
def partner_app_promotion(gid):
    """处理请求 /partner/app/<int:gid>/promotion。
    """
    gm = get_owned_game(gid)
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action") or "create"
        if action == "end":
            pid = request.form.get("pid", type=int)
            db.execute("UPDATE promotions SET status='ended' WHERE id=? AND game_id=?", (pid, gid))
            db.commit()
            flash("推广已结束。", "success")
            return redirect(url_for("partner_app_promotion", gid=gid))
        title = (request.form.get("title") or "").strip()
        blurb = (request.form.get("blurb") or "").strip()
        discount = min(90, max(0, request.form.get("discount", type=int) or 0))
        placement = request.form.get("placement") or "specials"
        if placement not in ("homepage", "specials", "category"):
            placement = "specials"
        starts = (request.form.get("starts_on") or "").strip() or date.today().isoformat()
        ends = (request.form.get("ends_on") or "").strip() or starts
        if len(title) < 2 or ends < starts:
            flash("请填写活动名称，并保证结束日期不早于开始日期。", "error")
            return redirect(url_for("partner_app_promotion", gid=gid))
        today = date.today().isoformat()
        status = "live" if starts <= today <= ends else ("scheduled" if starts > today else "ended")
        db.execute(
            "INSERT INTO promotions (game_id, title, blurb, discount, placement, starts_on, ends_on, status) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (gid, title, blurb, discount, placement, starts, ends, status))
        db.commit()
        flash("推广已保存。游戏和软件保持免费，折扣不会改变获取方式。", "success")
        return redirect(url_for("partner_app_promotion", gid=gid))
    promos = db.execute("SELECT * FROM promotions WHERE game_id=? ORDER BY id DESC", (gid,)).fetchall()
    return render_template("partner/app_promotion.html", game=gm, promos=promos)


INSTALL_METHODS = (
    ("archive", "压缩包直接解压"),
    ("installer", "可执行程序静默安装"),
    ("other", "其他文件直接复制"),
)


def ensure_sdk(db, gid):
    """Ensure sdk。
    """
    row = db.execute("SELECT * FROM sdk_settings WHERE game_id=?", (gid,)).fetchone()
    if row is None:
        db.execute(
            "INSERT INTO sdk_settings (game_id, api_key, install_dir, launch_exe) VALUES (?,?,?,?)",
            (gid, "yqzx_" + secrets.token_hex(16), "YQZX/{}".format(gid), "game.exe"))
        db.commit()
        row = db.execute("SELECT * FROM sdk_settings WHERE game_id=?", (gid,)).fetchone()
    return row


def _safe_save_name(name):
    """内部辅助函数：safe save name。
    """
    if not name or len(name) > 80 or ".." in name or name.startswith(("/", "\\")):
        return None
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./-")
    if any(ch not in allowed for ch in name):
        return None
    return name.replace("\\", "/")


def _client_token_row():
    """内部辅助函数：client token row。
    """
    header = request.headers.get("Authorization") or ""
    if not header.startswith("Bearer "):
        return None
    token = header[7:].strip()
    if not token:
        return None
    return get_db().execute("SELECT * FROM client_tokens WHERE token=?", (token,)).fetchone()


def _api_user_owns(db, user_id, gid):
    """内部辅助函数：api user owns。
    """
    owned = db.execute("SELECT 1 FROM library WHERE user_id=? AND game_id=?", (user_id, gid)).fetchone()
    if owned:
        return True
    owner = db.execute("SELECT owner_id FROM games WHERE id=?", (gid,)).fetchone()
    return owner is not None and owner["owner_id"] == user_id


@app.route("/partner/app/<int:gid>/sdk", methods=["GET", "POST"])
@login_required
def partner_app_sdk(gid):
    """处理请求 /partner/app/<int:gid>/sdk。
    """
    gm = get_owned_game(gid)
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action") or "save"
        if action == "rotate":
            db.execute("UPDATE sdk_settings SET api_key=? WHERE game_id=?", ("yqzx_" + secrets.token_hex(16), gid))
            db.execute("DELETE FROM client_tokens WHERE game_id=?", (gid,))
            db.commit()
            flash("服务端密钥已更换，旧的客户端令牌已失效。", "success")
            return redirect(url_for("partner_app_sdk", gid=gid))
        launch_args = (request.form.get("launch_args") or "").strip()[:200]
        prereq = (request.form.get("prereq") or "").strip()[:300]
        save_dir = (request.form.get("save_dir") or "").strip()[:200]
        if save_dir and ".." in save_dir.replace("\\", "/").split("/"):
            flash("存档位置不能包含 ..。", "error")
            return redirect(url_for("partner_app_sdk", gid=gid))
        # 存档方式：local（仅本地）/ cloud（仅云）/ both（本地 + 云双写）
        save_mode = request.form.get("save_mode") or "both"
        if save_mode not in ("local", "cloud", "both"):
            save_mode = "both"
        # 多路径：每行一个，兼容环境变量与通配符；统一校验非法路径
        raw_paths = request.form.get("save_paths") or ""
        paths = []
        for line in raw_paths.splitlines():
            p = line.strip()
            if not p:
                continue
            if "\x00" in p or ".." in p.replace("\\", "/").split("/"):
                flash("存档路径列表中有非法路径（不能包含 ..）。", "error")
                return redirect(url_for("partner_app_sdk", gid=gid))
            paths.append(p[:200])
        save_paths = "\n".join(paths)[:2000]
        cloud_enabled = 1 if request.form.get("cloud_enabled") else 0
        cloud_root = _safe_save_name((request.form.get("cloud_root") or "saves").strip()) or "saves"
        quota_mb = min(256, max(1, request.form.get("quota_mb", type=int) or 10))
        ensure_sdk(db, gid)
        db.execute(
            "UPDATE sdk_settings SET launch_args=?, prereq=?, save_dir=?, save_mode=?, save_paths=?, "
            "cloud_enabled=?, cloud_quota=?, cloud_root=? WHERE game_id=?",
            (launch_args, prereq, save_dir, save_mode, save_paths,
             cloud_enabled, quota_mb * 1024 * 1024, cloud_root, gid))
        db.commit()
        _write_app_settings(gid)
        flash("yqzxhubwork 配置已保存。", "success")
        return redirect(url_for("partner_app_sdk", gid=gid))
    settings = ensure_sdk(db, gid)
    saves = db.execute(
        "SELECT c.name, c.size, c.updated_at, u.username FROM cloud_saves c JOIN users u ON u.id=c.user_id "
        "WHERE c.game_id=? ORDER BY c.updated_at DESC LIMIT 20", (gid,)).fetchall()
    return render_template("partner/app_sdk.html", game=gm, settings=settings, saves=saves)


# ---------------------------------------------------------------- 成就管理
@app.route("/partner/app/<int:gid>/achievements", methods=["GET", "POST"])
@login_required
def partner_app_achievements(gid):
    """开发者为应用配置成就；玩家通过 yqzxhubwork API 解锁。"""
    gm = get_owned_game(gid)
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action") or "create"
        aid = request.form.get("aid", type=int)
        if action == "delete" and aid:
            db.execute("DELETE FROM achievements WHERE id=? AND game_id=?", (aid, gid))
            db.execute("DELETE FROM user_achievements WHERE achievement_id=?", (aid,))
            db.commit()
            flash("成就已删除。", "success")
            return redirect(url_for("partner_app_achievements", gid=gid))
        code = re.sub(r"[^A-Za-z0-9_-]", "", (request.form.get("code") or "").strip())[:40]
        name = (request.form.get("name") or "").strip()[:60]
        description = (request.form.get("description") or "").strip()[:200]
        icon = (request.form.get("icon") or "").strip()[:60] or "🏆"
        try:
            points = max(0, int(request.form.get("points", 0)))
            exp = max(0, int(request.form.get("exp", 0)))
        except (TypeError, ValueError):
            points, exp = 0, 0
        if not code or len(name) < 1:
            flash("请填写成就编号与名称。", "error")
            return redirect(url_for("partner_app_achievements", gid=gid))
        if db.execute("SELECT 1 FROM achievements WHERE game_id=? AND code=? AND id!=?",
                      (gid, code, aid or 0)).fetchone():
            flash("该成就编号已存在。", "error")
            return redirect(url_for("partner_app_achievements", gid=gid))
        if action == "edit" and aid:
            db.execute("UPDATE achievements SET code=?, name=?, description=?, icon=?, points=?, exp=? "
                       "WHERE id=? AND game_id=?", (code, name, description, icon, points, exp, aid, gid))
            flash("成就已更新。", "success")
        else:
            db.execute("INSERT INTO achievements (game_id, code, name, description, icon, points, exp) "
                       "VALUES (?,?,?,?,?,?,?)", (gid, code, name, description, icon, points, exp))
            flash("成就已创建。", "success")
        db.commit()
        return redirect(url_for("partner_app_achievements", gid=gid))
    achievements = db.execute("SELECT * FROM achievements WHERE game_id=? ORDER BY id", (gid,)).fetchall()
    return render_template("partner/app_achievements.html", game=gm, achievements=achievements)


def _require_client(appid):
    """内部辅助函数：require client。
    """
    row = _client_token_row()
    if row is None or row["game_id"] != appid:
        return None, (jsonify(ok=False, error="需要该应用的客户端令牌。"), 401)
    if not _api_user_owns(get_db(), row["user_id"], appid):
        return None, (jsonify(ok=False, error="当前账号未拥有此应用。"), 403)
    return row, None


@app.route("/api/yqzxhubwork/v1/auth", methods=["POST"])
@app.route("/api/yqzxwork/v1/auth", methods=["POST"])
def yqzxwork_auth():
    """处理请求 /api/yqzxhubwork/v1/auth。
    """
    payload = request.get_json(silent=True) or {}
    username = (payload.get("username") or "").strip()
    password = payload.get("password") or ""
    appid = payload.get("appid")
    if not isinstance(appid, int):
        return jsonify(ok=False, error="appid 必须是整数。"), 400
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if user is None or not check_password_hash(user["password_hash"], password):
        return jsonify(ok=False, error="账号或密码不正确。"), 401
    if user["banned"]:
        return jsonify(ok=False, error="账号已封禁。"), 403
    game = db.execute("SELECT id, name FROM games WHERE id=?", (appid,)).fetchone()
    if game is None:
        return jsonify(ok=False, error="应用不存在。"), 404
    if not _api_user_owns(db, user["id"], appid):
        return jsonify(ok=False, error="当前账号未拥有此应用。"), 403
    token = secrets.token_hex(24)
    db.execute("INSERT INTO client_tokens (token, user_id, game_id) VALUES (?,?,?)", (token, user["id"], appid))
    db.commit()
    settings = ensure_sdk(db, appid)
    return jsonify(ok=True, token=token, appid=appid, name=game["name"], persona=user["nickname"],
                   cloud=bool(settings["cloud_enabled"]),
                   save_mode=settings["save_mode"] if "save_mode" in settings.keys() else "both")


@app.route("/api/yqzxhubwork/v1/apps/<int:appid>/install")
@app.route("/api/yqzxwork/v1/apps/<int:appid>/install")
def yqzxwork_install(appid):
    """处理请求 /api/yqzxhubwork/v1/apps/<int:appid>/install。
    """
    row, err = _require_client(appid)
    if err:
        return err
    db = get_db()
    game = db.execute("SELECT id, name FROM games WHERE id=?", (appid,)).fetchone()
    settings = ensure_sdk(db, appid)
    build = current_build_for_user(db, appid, row["user_id"])
    build_method = build["install_method"] if build is not None and "install_method" in build.keys() else settings["install_method"]
    build_installer_args = (build["installer_args"] if build is not None and "installer_args" in build.keys()
                            else (settings["installer_args"] if "installer_args" in settings.keys() else ""))
    build_launch = (build["launch_exe"] if build is not None and "launch_exe" in build.keys() and build["launch_exe"]
                    else settings["launch_exe"])
    return jsonify(ok=True, appid=appid, name=game["name"], install={
        "method": build_method,
        "directory": settings["install_dir"],
        "launch": build_launch,
        "arguments": settings["launch_args"],
        "installer_args": build_installer_args or "",
        "prerequisites": settings["prereq"],
        "save_dir": settings["save_dir"] if "save_dir" in settings.keys() else "",
        "save_paths": [p for p in (settings["save_paths"] if "save_paths" in settings.keys() else "").splitlines() if p.strip()],
        "save_mode": settings["save_mode"] if "save_mode" in settings.keys() else "both",
        "cloud": bool(settings["cloud_enabled"]),
        "cloud_root": settings["cloud_root"] if "cloud_root" in settings.keys() else "saves",
    }, build=None if build is None else {
        "id": build["id"],
        "version": build["version"],
        "branch": build["branch"],
        "filename": build["filename"],
        "bytes": build["filesize"],
        "method": build_method,
        "installer_args": build_installer_args or "",
        "launch_exe": build_launch,
        "download": url_for("yqzxwork_build", appid=appid),
    }, user_id=row["user_id"])


@app.route("/api/yqzxhubwork/v1/apps/<int:appid>/build")
@app.route("/api/yqzxwork/v1/apps/<int:appid>/build")
def yqzxwork_build(appid):
    """处理请求 /api/yqzxhubwork/v1/apps/<int:appid>/build。
    """
    row, err = _require_client(appid)
    if err:
        return err
    build = current_build_for_user(get_db(), appid, row["user_id"])
    if build is None:
        return jsonify(ok=False, error="还没有已发布的默认分支构建。"), 404
    return _send_build(build)


def _cloud_list_for(appid, user_id):
    """内部辅助函数：cloud list for。
    """
    settings = ensure_sdk(get_db(), appid)
    if not settings["cloud_enabled"]:
        return jsonify(ok=False, error="此应用未开启云存档。"), 403
    db = get_db()
    files = db.execute(
        "SELECT name, size, updated_at FROM cloud_saves WHERE game_id=? AND user_id=? ORDER BY name",
        (appid, user_id)).fetchall()
    used = sum(f["size"] for f in files)
    result = []
    for f in files:
        vcount = db.execute(
            "SELECT COUNT(*) FROM cloud_save_versions WHERE game_id=? AND user_id=? AND name=?",
            (appid, user_id, f["name"])).fetchone()[0]
        result.append({"name": f["name"], "bytes": f["size"], "updated_at": f["updated_at"],
                       "versions": vcount})
    return jsonify(ok=True, root=settings["cloud_root"], quota=settings["cloud_quota"], used=used,
                   files=result)


def _cloud_file_for(appid, user_id, name):
    """内部辅助函数：cloud file for。
    """
    db = get_db()
    settings = ensure_sdk(db, appid)
    if not settings["cloud_enabled"]:
        return jsonify(ok=False, error="此应用未开启云存档。"), 403
    safe = _safe_save_name(name)
    if safe is None:
        return jsonify(ok=False, error="存档名不合法。"), 400
    if request.method == "GET":
        item = db.execute(
            "SELECT body, updated_at FROM cloud_saves WHERE game_id=? AND user_id=? AND name=?",
            (appid, user_id, safe)).fetchone()
        if item is None:
            return jsonify(ok=False, error="存档不存在。"), 404
        resp = Response(item["body"], mimetype="application/octet-stream")
        resp.headers["X-YQZX-Updated"] = item["updated_at"]
        resp.headers["ETag"] = '"{}"'.format(hashlib.md5(item["body"]).hexdigest())
        return resp
    if request.method == "DELETE":
        db.execute("DELETE FROM cloud_saves WHERE game_id=? AND user_id=? AND name=?", (appid, user_id, safe))
        db.execute("DELETE FROM cloud_save_versions WHERE game_id=? AND user_id=? AND name=?", (appid, user_id, safe))
        db.commit()
        return jsonify(ok=True, deleted=safe)
    body = request.get_data(cache=False) or b""
    single_max = min(settings["cloud_quota"], 4 * 1024 * 1024)  # 单文件上限 4MB，且不超过总配额
    if len(body) > single_max:
        return jsonify(ok=False, error="单个存档不能超过 {}MB。".format(round(single_max / 1024 / 1024, 1))), 413
    used = db.execute(
        "SELECT COALESCE(SUM(size),0) FROM cloud_saves WHERE game_id=? AND user_id=? AND name!=?",
        (appid, user_id, safe)).fetchone()[0]
    if used + len(body) > settings["cloud_quota"]:
        return jsonify(ok=False, error="超出云存档配额。"), 413
    # 覆盖前把旧版本归档（最多保留 5 个历史版本），支持客户端回滚。
    old = db.execute(
        "SELECT body, size FROM cloud_saves WHERE game_id=? AND user_id=? AND name=?",
        (appid, user_id, safe)).fetchone()
    if old is not None:
        next_ver = db.execute(
            "SELECT COALESCE(MAX(version),0)+1 FROM cloud_save_versions WHERE game_id=? AND user_id=? AND name=?",
            (appid, user_id, safe)).fetchone()[0]
        db.execute(
            "INSERT INTO cloud_save_versions (game_id, user_id, name, version, body, size) VALUES (?,?,?,?,?,?)",
            (appid, user_id, safe, next_ver, old["body"], old["size"]))
        db.execute(
            "DELETE FROM cloud_save_versions WHERE game_id=? AND user_id=? AND name=? AND version <= ?",
            (appid, user_id, safe, next_ver - CLOUD_VERSION_KEEP))
    db.execute(
        "INSERT INTO cloud_saves (game_id, user_id, name, size, body, updated_at) VALUES (?,?,?,?,?,datetime('now','localtime')) "
        "ON CONFLICT(game_id, user_id, name) DO UPDATE SET size=excluded.size, body=excluded.body, "
        "updated_at=datetime('now','localtime')",
        (appid, user_id, safe, len(body), body))
    db.commit()
    return jsonify(ok=True, name=safe, bytes=len(body), etag=hashlib.md5(body).hexdigest())


@app.route("/api/yqzxhubwork/v1/apps/<int:appid>/cloud", methods=["GET"])
@app.route("/api/yqzxwork/v1/apps/<int:appid>/cloud", methods=["GET"])
def yqzxwork_cloud_list(appid):
    """处理请求 /api/yqzxhubwork/v1/apps/<int:appid>/cloud。
    """
    row, err = _require_client(appid)
    if err:
        return err
    return _cloud_list_for(appid, row["user_id"])


@app.route("/api/yqzxhubwork/v1/apps/<int:appid>/cloud/<path:name>", methods=["GET", "PUT", "DELETE"])
@app.route("/api/yqzxwork/v1/apps/<int:appid>/cloud/<path:name>", methods=["GET", "PUT", "DELETE"])
def yqzxwork_cloud_file(appid, name):
    """处理请求 /api/yqzxhubwork/v1/apps/<int:appid>/cloud/<path:name>。
    """
    row, err = _require_client(appid)
    if err:
        return err
    return _cloud_file_for(appid, row["user_id"], name)


@app.route("/api/yqzxhubwork/v1/apps/<int:appid>/cloud/<path:name>/versions", methods=["GET"])
@app.route("/api/yqzxwork/v1/apps/<int:appid>/cloud/<path:name>/versions", methods=["GET"])
def yqzxwork_cloud_versions(appid, name):
    """列出某个云存档的历史版本。"""
    row, err = _require_client(appid)
    if err:
        return err
    safe = _safe_save_name(name)
    if safe is None:
        return jsonify(ok=False, error="存档名不合法。"), 400
    versions = get_db().execute(
        "SELECT version, size, created_at FROM cloud_save_versions WHERE game_id=? AND user_id=? AND name=? "
        "ORDER BY version DESC", (appid, row["user_id"], safe)).fetchall()
    return jsonify(ok=True, versions=[{
        "version": v["version"], "bytes": v["size"], "created_at": v["created_at"]
    } for v in versions])


@app.route("/api/yqzxhubwork/v1/apps/<int:appid>/cloud/<path:name>/restore", methods=["POST"])
@app.route("/api/yqzxwork/v1/apps/<int:appid>/cloud/<path:name>/restore", methods=["POST"])
def yqzxwork_cloud_restore(appid, name):
    """把某个历史版本恢复为当前存档。"""
    row, err = _require_client(appid)
    if err:
        return err
    safe = _safe_save_name(name)
    payload = request.get_json(silent=True) or {}
    try:
        version = int(payload.get("version", 0))
    except (TypeError, ValueError):
        version = 0
    db = get_db()
    v = db.execute(
        "SELECT body, size FROM cloud_save_versions WHERE game_id=? AND user_id=? AND name=? AND version=?",
        (appid, row["user_id"], safe, version)).fetchone()
    if v is None:
        return jsonify(ok=False, error="该版本不存在。"), 404
    db.execute(
        "INSERT INTO cloud_saves (game_id, user_id, name, size, body, updated_at) VALUES (?,?,?,?,?,datetime('now','localtime')) "
        "ON CONFLICT(game_id, user_id, name) DO UPDATE SET size=excluded.size, body=excluded.body, "
        "updated_at=datetime('now','localtime')",
        (appid, row["user_id"], safe, v["size"], v["body"]))
    db.commit()
    return jsonify(ok=True, name=safe, version=version, bytes=v["size"])


# ---------------------------------------------------------------- yqzxhubwork 成就 API
@app.route("/api/yqzxhubwork/v1/apps/<int:appid>/achievements", methods=["GET"])
@app.route("/api/yqzxwork/v1/apps/<int:appid>/achievements", methods=["GET"])
def yqzxwork_achievements(appid):
    """列出应用成就与当前用户的解锁状态。"""
    row, err = _require_client(appid)
    if err:
        return err
    db = get_db()
    uid = row["user_id"]
    rows = db.execute(
        "SELECT a.*, CASE WHEN ua.user_id IS NULL THEN 0 ELSE 1 END AS unlocked, "
        "ua.unlocked_at FROM achievements a LEFT JOIN user_achievements ua "
        "ON ua.achievement_id=a.id AND ua.user_id=? WHERE a.game_id=? AND a.status='approved' ORDER BY a.id",
        (uid, appid)).fetchall()
    return jsonify(ok=True, achievements=[{
        "code": a["code"], "name": a["name"], "description": a["description"],
        "icon": a["icon"], "points": a["points"], "exp": a["exp"],
        "unlocked": bool(a["unlocked"]), "unlocked_at": a["unlocked_at"] or "",
    } for a in rows])


@app.route("/api/yqzxhubwork/v1/apps/<int:appid>/achievements/<code>/unlock", methods=["POST"])
@app.route("/api/yqzxwork/v1/apps/<int:appid>/achievements/<code>/unlock", methods=["POST"])
def yqzxwork_achievement_unlock(appid, code):
    """解锁成就：发放配置好的点数与经验；已解锁则幂等返回。"""
    row, err = _require_client(appid)
    if err:
        return err
    db = get_db()
    uid = row["user_id"]
    ach = db.execute("SELECT * FROM achievements WHERE game_id=? AND code=? AND status='approved'",
                     (appid, code)).fetchone()
    if ach is None:
        return jsonify(ok=False, error="成就不存在。"), 404
    if db.execute("SELECT 1 FROM user_achievements WHERE user_id=? AND achievement_id=?",
                  (uid, ach["id"])).fetchone():
        return jsonify(ok=True, unlocked=False, error="成就已解锁。")
    db.execute("INSERT INTO user_achievements (user_id, achievement_id) VALUES (?,?)", (uid, ach["id"]))
    if ach["points"]:
        add_points(db, uid, ach["points"], "成就解锁：" + ach["name"])
    if ach["exp"]:
        add_exp(db, uid, ach["exp"], "成就解锁：" + ach["name"])
    db.commit()
    balance = db.execute("SELECT wallet_cents FROM users WHERE id=?", (uid,)).fetchone()[0]
    return jsonify(ok=True, unlocked=True, code=code, name=ach["name"],
                   points=ach["points"], exp=ach["exp"], wallet=balance)


def _account_user():
    """内部辅助函数：account user。
    """
    header = request.headers.get("Authorization") or ""
    if not header.startswith("Bearer "):
        return None
    token = header[7:].strip()
    if not token:
        return None
    return get_db().execute(
        "SELECT u.* FROM account_tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",
        (token,)).fetchone()


def _account_owns(appid):
    """内部辅助函数：account owns。
    """
    user = _account_user()
    if user is None:
        return None, (jsonify(ok=False, error="请先登录。"), 401)
    if user["banned"]:
        return None, (jsonify(ok=False, error="账号已封禁。"), 403)
    db = get_db()
    if db.execute("SELECT id FROM games WHERE id=?", (appid,)).fetchone() is None:
        return None, (jsonify(ok=False, error="应用不存在。"), 404)
    if not _api_user_owns(db, user["id"], appid):
        return None, (jsonify(ok=False, error="当前账号未拥有此应用。"), 403)
    return user, None


def _published_build(db, appid):
    """内部辅助函数：published build。
    """
    return current_build_row(db, appid)


def _install_view(settings, appid):
    """内部辅助函数：install view。
    """
    if settings is None:
        return {
            "method": "archive", "directory": "YQZX/{}".format(appid), "launch": "game.exe",
            "arguments": "", "installer_args": "", "prerequisites": "", "cloud": False,
            "cloud_root": "saves", "save_dir": "",
        }
    return {
        "method": settings["install_method"] or "archive",
        "directory": (settings["install_dir"] or "").strip() or "YQZX/{}".format(appid),
        "launch": (settings["launch_exe"] or "").strip() or "game.exe",
        "arguments": settings["launch_args"] or "",
        "installer_args": (settings["installer_args"] or "").strip() if "installer_args" in settings.keys() else "",
        "prerequisites": settings["prereq"] or "",
        "cloud": bool(settings["cloud_enabled"]),
        "cloud_root": settings["cloud_root"] or "saves",
        "save_dir": (settings["save_dir"] or "").strip() if "save_dir" in settings.keys() else "",
    }


def _build_view(build):
    """内部辅助函数：build view。
    """
    if build is None:
        return None
    return {
        "id": build["id"], "version": build["version"], "branch": build["branch"],
        "filename": build["filename"], "bytes": build["filesize"],
        "method": build["install_method"] if "install_method" in build.keys() else "archive",
        "installer_args": build["installer_args"] if "installer_args" in build.keys() else "",
        "launch_exe": build["launch_exe"] if "launch_exe" in build.keys() else "",
    }


def _client_game(row, build, settings):
    """内部辅助函数：client game。
    """
    return {
        "appid": row["id"],
        "name": row["name"],
        "short_desc": row["short_desc"],
        "developer": row["developer"],
        "coming_soon": bool(row["coming_soon"]),
        "os": [part for part in (row["os"] or "").split(",") if part],
        "playtime_min": row["playtime_min"] or 0,
        "last_played": row["last_played"],
        "header": "/art/{}/header.svg".format(row["id"]),
        "capsule": "/art/{}/capsule.svg".format(row["id"]),
        "vertical": "/art/{}/vertical.svg".format(row["id"]),
        "library": "/art/{}/library.svg".format(row["id"]),
        "install": _install_view(settings, row["id"]),
        "build": _build_view(build),
    }


def _library_rows(db, user_id):
    """内部辅助函数：library rows。
    """
    rows = db.execute(
        "SELECT g.*, COALESCE(l.playtime_min, 0) AS playtime_min, l.last_played AS last_played "
        "FROM games g LEFT JOIN library l ON l.game_id=g.id AND l.user_id=? "
        "WHERE l.game_id IS NOT NULL OR g.owner_id=? ORDER BY g.name COLLATE NOCASE ASC",
        (user_id, user_id)).fetchall()
    ids = [r["id"] for r in rows]
    builds, settings = {}, {}
    if ids:
        marks = ",".join("?" * len(ids))
        query = (
            "SELECT b.* FROM builds b JOIN games g ON g.id=b.game_id "
            "WHERE b.game_id IN ({}) AND b.stored_name!='' AND b.id = COALESCE("
            "(SELECT b1.id FROM builds b1 WHERE b1.id=g.current_build_id AND b1.stored_name!=''), "
            "(SELECT MAX(b2.id) FROM builds b2 WHERE b2.game_id=g.id AND b2.branch='default' "
            "AND b2.status='published' AND b2.stored_name!=''))"
        ).format(marks)
        for item in db.execute(query, ids):
            builds[item["game_id"]] = item
        for item in db.execute("SELECT * FROM sdk_settings WHERE game_id IN ({})".format(marks), ids):
            settings[item["game_id"]] = item
    return [_client_game(row, builds.get(row["id"]), settings.get(row["id"])) for row in rows]


@app.route("/api/client/v1/login", methods=["POST"])
def client_login():
    """处理请求 /api/client/v1/login。
    """
    payload = request.get_json(silent=True) or {}
    username = (payload.get("username") or "").strip()
    password = payload.get("password") or ""
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if user is None or not check_password_hash(user["password_hash"], password):
        return jsonify(ok=False, error="账号或密码不正确。"), 401
    if user["banned"]:
        return jsonify(ok=False, error="账号已封禁。"), 403
    token = secrets.token_hex(24)
    db.execute("INSERT INTO account_tokens (token, user_id) VALUES (?,?)", (token, user["id"]))
    db.commit()
    return jsonify(ok=True, token=token, user=_client_profile(db, user))


@app.route("/api/client/v1/register", methods=["POST"])
def client_register():
    """客户端内置注册：与网页注册同规则，初始 0 点。"""
    payload = request.get_json(silent=True) or {}
    username = (payload.get("username") or "").strip()
    password = payload.get("password") or ""
    nickname = (payload.get("nickname") or "").strip() or username
    errors = []
    if not (3 <= len(username) <= 32) or not username.replace("_", "").isalnum():
        errors.append("账户名称需为 3-32 位字母、数字或下划线。")
    if len(password) < 6:
        errors.append("密码至少 6 位。")
    db = get_db()
    if not errors and db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        errors.append("该账户名称已被占用。")
    if errors:
        return jsonify(ok=False, error="；".join(errors)), 400
    cur = db.execute("INSERT INTO users (username, password_hash, nickname, hue, wallet_cents) VALUES (?,?,?,?,?)",
                     (username, generate_password_hash(password), nickname[:32],
                      secrets.randbelow(360), 0))
    db.commit()
    token = secrets.token_hex(24)
    db.execute("INSERT INTO account_tokens (token, user_id) VALUES (?,?)", (token, cur.lastrowid))
    db.commit()
    user = db.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone()
    return jsonify(ok=True, token=token, user=_client_profile(db, user))


@app.route("/api/client/v1/points/claim", methods=["POST"])
def client_claim_points():
    """客户端每日签到，获得 100 点。"""
    user, err = _require_account()
    if err:
        return err
    db = get_db()
    if _claimed_today(db, user["id"]):
        return jsonify(ok=True, claimed=False, wallet=user["wallet_cents"],
                       error="今天已经签到过了。")
    rules = points_rules()
    streak = _apply_signin(db, user["id"], rules)
    db.commit()
    balance = db.execute("SELECT wallet_cents FROM users WHERE id=?", (user["id"],)).fetchone()[0]
    return jsonify(ok=True, claimed=True, wallet=balance, streak=streak,
                   exp_gain=rules["exp_signin"] + (rules["exp_signin_streak"] if streak > 1 else 0))


@app.route("/api/client/v1/logout", methods=["POST"])
def client_logout():
    """处理请求 /api/client/v1/logout。
    """
    header = request.headers.get("Authorization") or ""
    if header.startswith("Bearer "):
        token = header[7:].strip()
        if token:
            db = get_db()
            row = db.execute("SELECT user_id FROM account_tokens WHERE token=?", (token,)).fetchone()
            if row is not None:
                _set_offline(db, row["user_id"])
            db.execute("DELETE FROM account_tokens WHERE token=?", (token,))
            db.commit()
    return jsonify(ok=True)


@app.route("/api/client/v1/web-ticket", methods=["POST"])
def client_web_ticket():
    """处理请求 /api/client/v1/web-ticket。
    """
    user, err = _require_account()
    if err:
        return err
    payload = request.get_json(silent=True) or {}
    nxt = payload.get("next") or "/"
    if not (isinstance(nxt, str) and nxt.startswith("/") and not nxt.startswith("//")):
        nxt = "/"
    db = get_db()
    now = int(time.time())
    db.execute("DELETE FROM web_tickets WHERE expires_at < ?", (now,))
    ticket = secrets.token_hex(24)
    db.execute("INSERT INTO web_tickets (ticket, user_id, expires_at) VALUES (?,?,?)",
               (ticket, user["id"], now + 120))
    db.commit()
    return jsonify(ok=True,
                   path="/client-login?ticket=" + ticket + "&embed=1&next=" + quote(nxt, safe="/"))


@app.route("/client-login")
def client_web_login():
    """处理请求 /client-login。
    """
    ticket = (request.args.get("ticket") or "").strip()
    db = get_db()
    row = db.execute("SELECT user_id, expires_at FROM web_tickets WHERE ticket=?", (ticket,)).fetchone()
    if row is None or row["expires_at"] < int(time.time()):
        abort(403)
    db.execute("DELETE FROM web_tickets WHERE ticket=?", (ticket,))
    db.commit()
    session["uid"] = row["user_id"]
    return redirect(_safe_next(url_for("index")))


@app.route("/api/client/v1/library", methods=["GET"])
def client_library():
    """处理请求 /api/client/v1/library。
    """
    user = _account_user()
    if user is None:
        return jsonify(ok=False, error="请先登录。"), 401
    if user["banned"]:
        return jsonify(ok=False, error="账号已封禁。"), 403
    db = get_db()
    return jsonify(ok=True, user=_client_profile(db, user), games=_library_rows(db, user["id"]))


@app.route("/api/client/v1/library/add", methods=["POST"])
def client_library_add():
    """客户端通过 yqzxhub:// 安装链接获取免费应用时，先加入库。"""
    user, err = _require_account()
    if err:
        return err
    payload = request.get_json(silent=True) or {}
    try:
        appid = int(payload.get("appid"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="应用编号无效。"), 400
    db = get_db()
    game = db.execute("SELECT * FROM games WHERE id=?", (appid,)).fetchone()
    if game is None or ("status" in game.keys() and game["status"] != "approved"):
        return jsonify(ok=False, error="应用不存在或尚未上架。"), 404
    if game["coming_soon"]:
        return jsonify(ok=False, error="应用尚未发行。"), 400
    owned = db.execute("SELECT 1 FROM library WHERE user_id=? AND game_id=?",
                       (user["id"], appid)).fetchone()
    if owned is None:
        db.execute("INSERT OR IGNORE INTO library (user_id, game_id) VALUES (?,?)", (user["id"], appid))
        db.execute("UPDATE games SET sales=sales+1 WHERE id=?", (appid,))
        db.commit()
    return jsonify(ok=True, appid=appid, name=game["name"])


@app.route("/api/client/v1/apps/<int:appid>")
def client_app_detail(appid):
    """处理请求 /api/client/v1/apps/<int:appid>。
    """
    user, err = _account_owns(appid)
    if err:
        return err
    games = [item for item in _library_rows(get_db(), user["id"]) if item["appid"] == appid]
    if not games:
        return jsonify(ok=False, error="当前账号未拥有此应用。"), 403
    return jsonify(ok=True, game=games[0])


@app.route("/api/client/v1/apps/<int:appid>/content")
def client_content(appid):
    """处理请求 /api/client/v1/apps/<int:appid>/content。
    """
    _user, err = _account_owns(appid)
    if err:
        return err
    build = _published_build(get_db(), appid)
    if build is None:
        return jsonify(ok=False, error="还没有已发布的默认分支构建。"), 404
    return _send_build(build)


@app.route("/api/client/v1/apps/<int:appid>/state", methods=["POST"])
def client_app_state(appid):
    """处理请求 /api/client/v1/apps/<int:appid>/state。
    """
    user, err = _account_owns(appid)
    if err:
        return err
    payload = request.get_json(silent=True) or {}
    minutes = payload.get("minutes", None)
    installed = payload.get("installed", None)
    if minutes is None and installed is None:
        return jsonify(ok=False, error="需要 minutes 或 installed。"), 400
    if minutes is not None and (isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0 or minutes > 1440):
        return jsonify(ok=False, error="minutes 必须是 0 到 1440 的整数。"), 400
    if installed is not None and not isinstance(installed, bool):
        return jsonify(ok=False, error="installed 必须是布尔值。"), 400
    db = get_db()
    row = db.execute(
        "SELECT playtime_min, installed FROM library WHERE user_id=? AND game_id=?",
        (user["id"], appid)).fetchone()
    playtime = (row["playtime_min"] if row else 0) + (minutes or 0)
    flag = row["installed"] if row else 0
    if installed is not None:
        flag = 1 if installed else 0
    if row is None:
        db.execute(
            "INSERT INTO library (user_id, game_id, playtime_min, last_played, installed) VALUES (?,?,?,?,?)",
            (user["id"], appid, playtime,
             datetime.now().strftime("%Y-%m-%d %H:%M:%S") if minutes is not None else None, flag))
    elif minutes is not None:
        db.execute(
            "UPDATE library SET playtime_min=?, last_played=datetime('now','localtime'), installed=? "
            "WHERE user_id=? AND game_id=?",
            (playtime, flag, user["id"], appid))
    else:
        db.execute("UPDATE library SET installed=? WHERE user_id=? AND game_id=?", (flag, user["id"], appid))
    db.commit()
    return jsonify(ok=True, playtime_min=playtime, installed=bool(flag))


@app.route("/api/client/v1/apps/<int:appid>/cloud", methods=["GET"])
def client_cloud_list(appid):
    """处理请求 /api/client/v1/apps/<int:appid>/cloud。
    """
    user, err = _account_owns(appid)
    if err:
        return err
    return _cloud_list_for(appid, user["id"])


@app.route("/api/client/v1/apps/<int:appid>/cloud/<path:name>", methods=["GET", "PUT", "DELETE"])
def client_cloud_file(appid, name):
    """处理请求 /api/client/v1/apps/<int:appid>/cloud/<path:name>。
    """
    user, err = _account_owns(appid)
    if err:
        return err
    return _cloud_file_for(appid, user["id"], name)


LEVEL_COLORS = [
    "#66c0f4", "#57cb22", "#a4d007", "#ffc82e", "#ffa726",
    "#ff7043", "#f06292", "#ab47bc", "#7e57c2", "#5c6bc0",
    "#42a5f5", "#26a69a", "#9ccc65", "#d4e157", "#ffca28",
]


def level_of(user_id):
    """按经验值返回 (level, level_color)，兼容旧的客户端调用。"""
    user = get_db().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if user is None:
        return 1, LEVEL_COLORS[0]
    return level_info(user)[0], level_info(user)[2]


def _client_profile(db, user):
    """内部辅助函数：client profile（含经验等级信息）。"""
    is_dev = db.execute("SELECT 1 FROM games WHERE owner_id=?", (user["id"],)).fetchone()
    if is_dev is None:
        is_dev = db.execute("SELECT 1 FROM developers WHERE owner_id=? AND status='approved'",
                            (user["id"],)).fetchone()
    level, progress, level_color = level_info(user)
    return {
        "id": user["id"],
        "username": user["username"],
        "persona": user["nickname"],
        "is_admin": bool(user["is_admin"]),
        "is_developer": is_dev is not None,
        "level": level,
        "level_color": level_color,
        "level_progress": progress,
        "exp": int(user["exp"] if "exp" in user.keys() else 0),
        "exp_per_level": points_rules()["exp_per_level"],
        "points": int(user["wallet_cents"] or 0),
        "claimed_today": _claimed_today(db, user["id"]),
    }


def _owned_app_ids(db, user_id):
    """内部辅助函数：owned app ids。
    """
    owned = {row[0] for row in db.execute("SELECT game_id FROM library WHERE user_id=?", (user_id,))}
    for row in db.execute("SELECT id FROM games WHERE owner_id=?", (user_id,)):
        owned.add(row[0])
    return owned


def _store_card(gm, owned):
    """内部辅助函数：store card。
    """
    return {
        "appid": gm["id"],
        "name": gm["name"],
        "developer": gm["developer"],
        "short_desc": gm["short_desc"],
        "price_text": "即将推出" if gm["coming_soon"] else fmt_price(gm["final_cents"]),
        "discount": gm["discount"],
        "review": gm["review_text"],
        "coming_soon": bool(gm["coming_soon"]),
        "owned": gm["id"] in owned,
        "tags": gm["tags_list"][:4],
        "header": "/art/{}/header.svg".format(gm["id"]),
        "capsule": "/art/{}/capsule.svg".format(gm["id"]),
        "vertical": "/art/{}/vertical.svg".format(gm["id"]),
    }


def _require_account():
    """内部辅助函数：require account。
    """
    user = _account_user()
    if user is None:
        return None, (jsonify(ok=False, error="请先登录。"), 401)
    if user["banned"]:
        return None, (jsonify(ok=False, error="账号已封禁。"), 403)
    return user, None


# ---------------------------------------------------------------- 客户端社交：好友 / 聊天 / 在线动态
CLIENT_ONLINE_SECONDS = 90
WEB_ONLINE_SECONDS = 10 * 60
ACTIVITY_DAYS = 7
OFFLINE_GRACE_SECONDS = 15 * 60


def _parse_stamp(text):
    """内部辅助函数：parse stamp。
    """
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def _seen_within(text, seconds):
    """内部辅助函数：seen within。
    """
    stamp = _parse_stamp(text)
    return bool(stamp and (datetime.now() - stamp).total_seconds() <= seconds)


def _latest_stamp(*values):
    """内部辅助函数：latest stamp。
    """
    best_text, best_stamp = "", None
    for value in values:
        stamp = _parse_stamp(value)
        if stamp is not None and (best_stamp is None or stamp > best_stamp):
            best_stamp, best_text = stamp, value
    return best_text


def _friend_rows(db, uid):
    """内部辅助函数：friend rows。
    """
    return db.execute(
        "SELECT u.id, u.username, u.nickname, u.last_seen, "
        "p.last_seen AS client_seen, p.appid AS now_appid, p.game_name AS now_game, "
        "lm.id AS last_id, lm.body AS last_body, lm.sender_id AS last_sender, lm.created_at AS last_at, "
        "(SELECT COUNT(*) FROM messages m WHERE m.sender_id=u.id AND m.recipient_id=? AND m.read_at IS NULL) AS unread "
        "FROM friends f JOIN users u ON u.id=f.friend_id "
        "LEFT JOIN client_presence p ON p.user_id=u.id "
        "LEFT JOIN messages lm ON lm.id=("
        "SELECT m.id FROM messages m WHERE (m.sender_id=u.id AND m.recipient_id=?) "
        "OR (m.sender_id=? AND m.recipient_id=u.id) ORDER BY m.id DESC LIMIT 1) "
        "WHERE f.user_id=?",
        (uid, uid, uid, uid)).fetchall()


def _friend_view(row, uid):
    """内部辅助函数：friend view。
    """
    client_online = _seen_within(row["client_seen"], CLIENT_ONLINE_SECONDS)
    web_online = _seen_within(row["last_seen"], WEB_ONLINE_SECONDS)
    online = client_online or web_online
    playing = None
    if client_online and row["now_appid"]:
        playing = {"appid": row["now_appid"], "name": row["now_game"] or ""}
    return {
        "id": row["id"],
        "username": row["username"],
        "nickname": row["nickname"],
        "online": online,
        "status": "playing" if playing else ("online" if online else "offline"),
        "playing": playing,
        "last_body": row["last_body"] or "",
        "last_id": row["last_id"] or 0,
        "last_mine": bool(row["last_sender"] and row["last_sender"] == uid),
        "last_at": row["last_at"] or "",
        "last_online": _latest_stamp(row["client_seen"], row["last_seen"]),
        "unread": row["unread"] or 0,
    }


def _friend_views(db, uid):
    """内部辅助函数：friend views。
    """
    friends = [_friend_view(row, uid) for row in _friend_rows(db, uid)]
    rank = {"playing": 0, "online": 1, "offline": 2}
    friends.sort(key=lambda item: (rank[item["status"]], item["nickname"] or item["username"]))
    return friends


def _one_friend(db, uid, other_id):
    """内部辅助函数：one friend。
    """
    for friend in _friend_views(db, uid):
        if friend["id"] == other_id:
            return friend
    return None


def _activity_text(row):
    """内部辅助函数：activity text。
    """
    if row["kind"] == "play":
        return "开始玩 " + (row["game_name"] or "游戏")
    if row["kind"] == "stop":
        return "结束了 " + (row["game_name"] or "游戏")
    return "上线了"


def _set_offline(db, uid, now=None):
    """内部辅助函数：set offline。
    """
    now = now or datetime.now()
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    gone = (now - timedelta(seconds=OFFLINE_GRACE_SECONDS)).strftime("%Y-%m-%d %H:%M:%S")
    previous = db.execute("SELECT * FROM client_presence WHERE user_id=?", (uid,)).fetchone()
    if previous and _seen_within(previous["last_seen"], CLIENT_ONLINE_SECONDS) and previous["appid"]:
        db.execute(
            "INSERT INTO friend_activities (user_id, kind, appid, game_name, created_at) "
            "VALUES (?,?,?,?,?)", (uid, "stop", previous["appid"], previous["game_name"] or "", stamp))
    if previous:
        db.execute("UPDATE client_presence SET last_seen=?, state='offline', appid=NULL, "
                   "game_name='', updated_at=? WHERE user_id=?", (gone, stamp, uid))
    db.execute("UPDATE users SET last_seen=? WHERE id=?", (gone, uid))
    db.commit()


def _social_payload(db, user):
    """内部辅助函数：social payload。
    """
    uid = user["id"]
    friends = _friend_views(db, uid)
    unread = sum(item["unread"] for item in friends)
    rows = db.execute(
        "SELECT a.id, a.user_id, a.kind, a.appid, a.game_name, a.created_at, u.nickname, u.username "
        "FROM friend_activities a JOIN users u ON u.id=a.user_id "
        "JOIN friends f ON f.friend_id=a.user_id AND f.user_id=? "
        "WHERE a.created_at >= datetime('now','localtime', ?) "
        "ORDER BY a.id DESC LIMIT 40",
        (uid, "-{} days".format(ACTIVITY_DAYS))).fetchall()
    activity = [{
        "id": row["id"], "user_id": row["user_id"], "nickname": row["nickname"],
        "username": row["username"], "kind": row["kind"], "appid": row["appid"],
        "game_name": row["game_name"] or "", "text": _activity_text(row),
        "at": row["created_at"] or "",
    } for row in rows]
    presence = db.execute(
        "SELECT last_seen, appid, game_name FROM client_presence WHERE user_id=?",
        (uid,)).fetchone()
    my_playing = None
    if presence and _seen_within(presence["last_seen"], CLIENT_ONLINE_SECONDS) and presence["appid"]:
        my_playing = {"appid": presence["appid"], "name": presence["game_name"] or ""}
    return {
        "friends": friends,
        "unread": unread,
        "online": len([item for item in friends if item["online"]]),
        "activity": activity,
        "me": {"id": uid, "nickname": user["nickname"], "playing": my_playing},
        "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _client_thread(db, me_id, other_id):
    """内部辅助函数：client thread。
    """
    rows = db.execute(
        "SELECT id, sender_id, body, created_at FROM messages "
        "WHERE (sender_id=? AND recipient_id=?) OR (sender_id=? AND recipient_id=?) ORDER BY id",
        (me_id, other_id, other_id, me_id)).fetchall()
    return [{
        "id": row["id"], "mine": row["sender_id"] == me_id,
        "body": row["body"], "created_at": row["created_at"] or "",
        "at": (row["created_at"] or "")[11:16],
    } for row in rows]


@app.route("/api/client/v1/social")
def client_social():
    """处理请求 /api/client/v1/social。
    """
    user, err = _require_account()
    if err:
        return err
    return jsonify(ok=True, **_social_payload(get_db(), user))


@app.route("/api/client/v1/social/thread/<int:uid>", methods=["GET", "POST"])
def client_social_thread(uid):
    """处理请求 /api/client/v1/social/thread/<int:uid>。
    """
    user, err = _require_account()
    if err:
        return err
    db = get_db()
    friend = _one_friend(db, user["id"], uid)
    if friend is None:
        return jsonify(ok=False, error="只能和好友聊天。"), 403
    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        body = (payload.get("body") or "").strip()
        if not body or len(body) > 500:
            return jsonify(ok=False, error="消息需要 1 到 500 个字。"), 400
        db.execute("INSERT INTO messages (sender_id, recipient_id, body) VALUES (?,?,?)",
                   (user["id"], uid, body))
        db.commit()
    else:
        db.execute(
            "UPDATE messages SET read_at=datetime('now','localtime') "
            "WHERE sender_id=? AND recipient_id=? AND read_at IS NULL",
            (uid, user["id"]))
        db.commit()
    return jsonify(ok=True, friend=friend, messages=_client_thread(db, user["id"], uid))


@app.route("/api/client/v1/social/friends", methods=["POST"])
def client_social_add():
    """处理请求 /api/client/v1/social/friends。
    """
    user, err = _require_account()
    if err:
        return err
    payload = request.get_json(silent=True) or {}
    username = (payload.get("username") or "").strip()
    db = get_db()
    other = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if other is None:
        return jsonify(ok=False, error="没有这个账户。"), 404
    if other["id"] == user["id"]:
        return jsonify(ok=False, error="不能添加自己。"), 400
    db.execute("INSERT OR IGNORE INTO friends (user_id, friend_id) VALUES (?,?)",
               (user["id"], other["id"]))
    db.execute("INSERT OR IGNORE INTO friends (user_id, friend_id) VALUES (?,?)",
               (other["id"], user["id"]))
    db.commit()
    return jsonify(ok=True, friend=_one_friend(db, user["id"], other["id"]), friend_id=other["id"])


@app.route("/api/client/v1/presence", methods=["POST"])
def client_presence_update():
    """处理请求 /api/client/v1/presence。
    """
    user, err = _require_account()
    if err:
        return err
    uid = user["id"]
    db = get_db()
    payload = request.get_json(silent=True) or {}
    now = datetime.now()
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    previous = db.execute("SELECT * FROM client_presence WHERE user_id=?", (uid,)).fetchone()
    fresh = bool(previous and _seen_within(previous["last_seen"], CLIENT_ONLINE_SECONDS))
    old_appid = previous["appid"] if previous else None
    old_game = (previous["game_name"] or "") if previous else ""

    def log_activity(kind, appid, game_name):
        """Log activity。
        """
        db.execute(
            "INSERT INTO friend_activities (user_id, kind, appid, game_name, created_at) "
            "VALUES (?,?,?,?,?)", (uid, kind, appid, game_name, stamp))

    if payload.get("offline"):
        _set_offline(db, uid, now)
        return jsonify(ok=True, online=False)

    appid = payload.get("appid")
    playing = bool(payload.get("playing"))
    game_name = ""
    if playing and isinstance(appid, int) and not isinstance(appid, bool):
        game = db.execute("SELECT name FROM games WHERE id=?", (appid,)).fetchone()
        if game is None:
            playing = False
        else:
            game_name = game["name"]
    else:
        playing = False

    if not fresh:
        log_activity("online", None, "")
    if playing and old_appid != appid:
        log_activity("play", appid, game_name)
    elif not playing and old_appid and fresh:
        log_activity("stop", old_appid, old_game)

    state = "playing" if playing else "online"
    if previous is None:
        db.execute(
            "INSERT INTO client_presence (user_id, last_seen, state, appid, game_name, updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (uid, stamp, state, appid if playing else None, game_name, stamp))
    else:
        db.execute(
            "UPDATE client_presence SET last_seen=?, state=?, appid=?, game_name=?, updated_at=? "
            "WHERE user_id=?",
            (stamp, state, appid if playing else None, game_name, stamp, uid))
    db.execute("UPDATE users SET last_seen=? WHERE id=?", (stamp, uid))
    db.execute("DELETE FROM friend_activities WHERE created_at < datetime('now','localtime','-30 days')")
    db.commit()
    return jsonify(ok=True, online=True, playing=bool(playing),
                   game_name=game_name)


def _news_for(db, appid):
    """内部辅助函数：news for。
    """
    game = db.execute("SELECT id, owner_id, developer FROM games WHERE id=?", (appid,)).fetchone()
    if game is None:
        return None
    items = []
    for promo in db.execute(
            "SELECT title, blurb, starts_on FROM promotions WHERE game_id=? ORDER BY id DESC LIMIT 6", (appid,)):
        items.append({
            "kind": "promo", "official": True, "title": promo["title"],
            "body": promo["blurb"] or "", "author": game["developer"], "date": promo["starts_on"] or "",
        })
    for topic in db.execute(
            "SELECT t.id, t.title, t.body, t.created_at, t.user_id, u.nickname FROM topics t "
            "JOIN users u ON u.id=t.user_id WHERE t.game_id=? ORDER BY t.id DESC LIMIT 8", (appid,)):
        items.append({
            "kind": "topic", "id": topic["id"],
            "official": bool(game["owner_id"] and topic["user_id"] == game["owner_id"]),
            "title": topic["title"], "body": (topic["body"] or "")[:180],
            "author": topic["nickname"], "date": (topic["created_at"] or "")[:16],
        })
    items.sort(key=lambda item: (0 if item["official"] else 1, item["date"]), reverse=False)
    official = [item for item in items if item["official"]]
    rest = [item for item in items if not item["official"]]
    official.sort(key=lambda item: item["date"], reverse=True)
    rest.sort(key=lambda item: item["date"], reverse=True)
    return official + rest


@app.route("/api/client/v1/store")
def client_store():
    """处理请求 /api/client/v1/store。
    """
    user, err = _require_account()
    if err:
        return err
    owned = _owned_app_ids(get_db(), user["id"])

    def cards(where, order, limit):
        """Cards。
        """
        return [_store_card(gm, owned) for gm in query_games(where, order=order, limit=limit)]

    return jsonify(ok=True, tags=[name for name, _hue in CATEGORY_TILES], rows=[
        {"id": "featured", "title": "精选", "games": cards("featured=1 AND coming_soon=0", "sales DESC", 6)},
        {"id": "new", "title": "新品", "games": cards("coming_soon=0", "release_date DESC", 8)},
        {"id": "top", "title": "热销", "games": cards("coming_soon=0", "sales DESC", 8)},
        {"id": "specials", "title": "特别优惠", "games": cards("discount>0", "discount DESC", 8)},
    ])


@app.route("/api/client/v1/browse")
def client_browse():
    """处理请求 /api/client/v1/browse。
    """
    user, err = _require_account()
    if err:
        return err
    term = (request.args.get("term") or "").strip()[:40]
    tag = (request.args.get("tag") or "").strip()
    sort = request.args.get("sort") or "relevance"
    if sort not in SORTS:
        sort = "relevance"
    where, params = ["1=1"], []
    if term:
        where.append("(name LIKE ? OR developer LIKE ? OR tags LIKE ?)")
        params += ["%" + term + "%"] * 3
    if tag:
        where.append("(',' || tags || ',') LIKE ?")
        params.append("%," + tag + ",%")
    owned = _owned_app_ids(get_db(), user["id"])
    games = query_games(" AND ".join(where), params, order=SORTS[sort][1], limit=24)
    return jsonify(ok=True, term=term, tag=tag, games=[_store_card(gm, owned) for gm in games])


@app.route("/api/client/v1/store/apps/<int:appid>")
def client_store_app(appid):
    """处理请求 /api/client/v1/store/apps/<int:appid>。
    """
    user, err = _require_account()
    if err:
        return err
    row = get_db().execute("SELECT {} FROM games WHERE id=?".format(GAME_COLS), (appid,)).fetchone()
    if row is None:
        return jsonify(ok=False, error="应用不存在。"), 404
    gm = game_view(row)
    if gm.get("status") != "approved":
        return jsonify(ok=False, error="应用尚未上架。"), 404
    owned = _owned_app_ids(get_db(), user["id"])
    card = _store_card(gm, owned)
    card.update(
        about=(gm["about"] or "")[:700],
        shots=["/art/{}/shot/{}.svg".format(appid, n) for n in (1, 2, 3, 4)],
        news=_news_for(get_db(), appid) or [],
    )
    return jsonify(ok=True, game=card)


@app.route("/api/client/v1/apps/<int:appid>/news")
def client_app_news(appid):
    """处理请求 /api/client/v1/apps/<int:appid>/news。
    """
    _user, err = _require_account()
    if err:
        return err
    items = _news_for(get_db(), appid)
    if items is None:
        return jsonify(ok=False, error="应用不存在。"), 404
    return jsonify(ok=True, items=items)


@app.route("/api/client/v1/community")
def client_community():
    """处理请求 /api/client/v1/community。
    """
    user, err = _require_account()
    if err:
        return err
    section = request.args.get("section") or "discuss"
    if section not in ("discuss", "guides", "workshop"):
        section = "discuss"
    appid = request.args.get("appid", type=int)
    db = get_db()
    if appid and db.execute("SELECT id FROM games WHERE id=?", (appid,)).fetchone() is None:
        appid = None
    hubs = []
    for hub in db.execute(
            "SELECT g.id, g.name, (SELECT COUNT(*) FROM topics t WHERE t.game_id=g.id) AS topics "
            "FROM games g ORDER BY topics DESC, g.sales DESC LIMIT 12"):
        hubs.append({
            "appid": hub["id"], "name": hub["name"], "topics": hub["topics"],
            "capsule": "/art/{}/capsule.svg".format(hub["id"]),
        })
    game_name = ""
    if appid:
        named = db.execute("SELECT name FROM games WHERE id=?", (appid,)).fetchone()
        game_name = named["name"] if named else ""
    payload = {"ok": True, "section": section, "appid": appid, "game": game_name, "hubs": hubs, "items": []}
    if section == "discuss":
        sql = ("SELECT t.id, t.title, t.created_at, t.user_id, t.game_id, u.nickname, g.name AS gname, g.owner_id, "
               "(SELECT COUNT(*) FROM topic_posts p WHERE p.topic_id=t.id) AS replies "
               "FROM topics t JOIN users u ON u.id=t.user_id LEFT JOIN games g ON g.id=t.game_id ")
        rows = db.execute(sql + ("WHERE t.game_id=? " if appid else "") + "ORDER BY t.id DESC LIMIT 40",
                          ((appid,) if appid else ())).fetchall()
        payload["items"] = [{
            "id": row["id"], "title": row["title"], "author": row["nickname"],
            "game": row["gname"] or "全站", "appid": row["game_id"],
            "date": (row["created_at"] or "")[:16], "replies": row["replies"],
            "official": bool(row["owner_id"] and row["user_id"] == row["owner_id"]),
        } for row in rows]
    elif section == "guides":
        sql = ("SELECT d.id, d.title, d.created_at, u.nickname, g.name AS gname FROM guides d "
               "JOIN users u ON u.id=d.user_id JOIN games g ON g.id=d.game_id ")
        rows = db.execute(sql + ("WHERE d.game_id=? " if appid else "") + "ORDER BY d.id DESC LIMIT 40",
                          ((appid,) if appid else ())).fetchall()
        payload["items"] = [{
            "id": row["id"], "title": row["title"], "author": row["nickname"],
            "game": row["gname"], "date": (row["created_at"] or "")[:16],
        } for row in rows]
    else:
        sql = ("SELECT w.title, w.summary, w.hue, u.nickname, g.name AS gname FROM workshop_items w "
               "JOIN users u ON u.id=w.user_id JOIN games g ON g.id=w.game_id ")
        rows = db.execute(sql + ("WHERE w.game_id=? " if appid else "") + "ORDER BY w.id DESC LIMIT 40",
                          ((appid,) if appid else ())).fetchall()
        payload["items"] = [{
            "title": row["title"], "body": row["summary"], "author": row["nickname"],
            "game": row["gname"], "hue": row["hue"],
        } for row in rows]
    return jsonify(payload)


@app.route("/api/client/v1/community/topics/<int:tid>")
def client_topic(tid):
    """处理请求 /api/client/v1/community/topics/<int:tid>。
    """
    _user, err = _require_account()
    if err:
        return err
    db = get_db()
    topic = db.execute(
        "SELECT t.*, u.nickname, g.name AS gname FROM topics t JOIN users u ON u.id=t.user_id "
        "LEFT JOIN games g ON g.id=t.game_id WHERE t.id=?", (tid,)).fetchone()
    if topic is None:
        return jsonify(ok=False, error="话题不存在。"), 404
    posts = db.execute(
        "SELECT p.body, p.created_at, u.nickname FROM topic_posts p JOIN users u ON u.id=p.user_id "
        "WHERE p.topic_id=? ORDER BY p.id", (tid,)).fetchall()
    return jsonify(ok=True, topic={
        "id": topic["id"], "title": topic["title"], "body": topic["body"],
        "author": topic["nickname"], "game": topic["gname"] or "全站", "appid": topic["game_id"],
        "date": (topic["created_at"] or "")[:16],
        "posts": [{"author": row["nickname"], "body": row["body"], "date": (row["created_at"] or "")[:16]} for row in posts],
    })


@app.route("/api/client/v1/community/guides/<int:did>")
def client_guide(did):
    """处理请求 /api/client/v1/community/guides/<int:did>。
    """
    _user, err = _require_account()
    if err:
        return err
    guide = get_db().execute(
        "SELECT d.title, d.body, d.created_at, d.game_id, u.nickname, g.name AS gname FROM guides d "
        "JOIN users u ON u.id=d.user_id JOIN games g ON g.id=d.game_id WHERE d.id=?", (did,)).fetchone()
    if guide is None:
        return jsonify(ok=False, error="指南不存在。"), 404
    return jsonify(ok=True, guide={
        "title": guide["title"], "body": guide["body"], "author": guide["nickname"],
        "game": guide["gname"], "appid": guide["game_id"], "date": (guide["created_at"] or "")[:16],
    })


@app.route("/partner/app/<int:gid>/keys", methods=["GET", "POST"])
@login_required
def partner_app_keys(gid):
    """处理请求 /partner/app/<int:gid>/keys。
    """
    gm = get_owned_game(gid)
    db = get_db()
    if request.method == "POST":
        n = min(100, max(1, request.form.get("count", type=int) or 1))
        for _ in range(n):
            key = "{}-{}-{}".format(secrets.token_hex(4).upper()[:5], secrets.token_hex(4).upper()[:5],
                                    secrets.token_hex(4).upper()[:5])
            db.execute("INSERT INTO steam_keys (game_id, key) VALUES (?,?)", (gid, key))
        db.commit()
        flash("已生成 {} 枚激活密钥。".format(n), "success")
        return redirect(url_for("partner_app_keys", gid=gid))
    keys = db.execute("SELECT * FROM steam_keys WHERE game_id=? ORDER BY id DESC LIMIT 50", (gid,)).fetchall()
    return render_template("partner/app_keys.html", game=gm, keys=keys)


@app.route("/partner/docs")
@login_required
def partner_docs():
    """处理请求 /partner/docs。
    """
    return render_template("partner/docs.html")


@app.route("/partner/support")
@login_required
def partner_support():
    """处理请求 /partner/support。
    """
    return render_template("partner/support.html")


# ---------------------------------------------------------------- 管理控制台
@app.route("/admin")
@admin_required
def admin_dashboard():
    """处理请求 /admin。
    """
    db = get_db()
    today = date.today().isoformat()

    def one(sql, args=()):
        """One。
        """
        return db.execute(sql, args).fetchone()[0]

    stats = dict(
        users=one("SELECT COUNT(*) FROM users"),
        games=one("SELECT COUNT(*) FROM games"),
        reviews=one("SELECT COUNT(*) FROM reviews"),
        orders=one("SELECT COUNT(*) FROM orders"),
        keys=one("SELECT COUNT(*) FROM steam_keys"),
        revenue=one("SELECT COALESCE(SUM(total_cents),0) FROM orders"),
        today_users=one("SELECT COUNT(*) FROM users WHERE substr(created_at,1,10)=?", (today,)),
        today_orders=one("SELECT COUNT(*) FROM orders WHERE substr(created_at,1,10)=?", (today,)),
        today_revenue=one("SELECT COALESCE(SUM(total_cents),0) FROM orders WHERE substr(created_at,1,10)=?", (today,)),
        online=one("SELECT COUNT(*) FROM users WHERE last_seen IS NOT NULL "
                   "AND last_seen >= datetime('now','localtime','-10 minutes')"),
        pending_friends=one("SELECT COUNT(*) FROM friend_requests WHERE status='pending'"),
        library=one("SELECT COUNT(*) FROM library"),
        messages=one("SELECT COUNT(*) FROM messages"),
        pending_games=one("SELECT COUNT(*) FROM games WHERE status='pending'"),
        rejected_games=one("SELECT COUNT(*) FROM games WHERE status='rejected'"),
        offline_games=one("SELECT COUNT(*) FROM games WHERE status='offline'"),
    )
    trend = []
    for i in range(6, -1, -1):
        d = (date.today() - timedelta(days=i)).isoformat()
        trend.append({
            "day": d[5:],
            "users": one("SELECT COUNT(*) FROM users WHERE substr(created_at,1,10)=?", (d,)),
            "orders": one("SELECT COUNT(*) FROM orders WHERE substr(created_at,1,10)=?", (d,)),
        })
    max_v = max([max(t["users"], t["orders"]) for t in trend] + [1])
    for t in trend:
        t["users_pct"] = int(round(t["users"] * 100.0 / max_v))
        t["orders_pct"] = int(round(t["orders"] * 100.0 / max_v))
    recent_orders = db.execute(
        "SELECT o.*, u.username, u.nickname FROM orders o JOIN users u ON u.id=o.user_id ORDER BY o.id DESC LIMIT 8").fetchall()
    recent_users = db.execute("SELECT * FROM users ORDER BY id DESC LIMIT 8").fetchall()
    recent_reviews = db.execute(
        "SELECT r.*, u.nickname, g.name AS gname FROM reviews r JOIN users u ON u.id=r.user_id "
        "JOIN games g ON g.id=r.game_id ORDER BY r.id DESC LIMIT 6").fetchall()
    return render_template("admin/dashboard.html", stats=stats, trend=trend, recent_orders=recent_orders,
                           recent_users=recent_users, recent_reviews=recent_reviews)


# ---------------------------------------------------------------- 管理后台：站点设置
@app.route("/admin/settings", methods=["GET", "POST"])
@admin_required
def admin_settings():
    """站点设置：页面布局、视觉样式、权限开关、积分规则、点数商店推荐。"""
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action") or "save"
        if action == "save_layout":
            # 首页板块：按表单提交顺序保存勾选的板块 key。
            selected = [k for k in HOME_SECTIONS if request.form.get("sec_" + k[0])]
            order = request.form.getlist("section_order")
            if order:
                selected.sort(key=lambda k: order.index(k[0]) if k[0] in order else 999)
            set_setting("home_sections", json.dumps(selected, ensure_ascii=False))
            flash("页面布局已保存。", "success")
        elif action == "save_theme":
            accent = (request.form.get("accent") or "").strip()
            bg_page = (request.form.get("bg_page") or "").strip()
            try:
                radius = int(request.form.get("radius", 12))
            except (TypeError, ValueError):
                radius = 12
            set_setting("theme", json.dumps({"accent": accent, "bg_page": bg_page, "radius": radius}))
            flash("视觉样式已保存。", "success")
        elif action == "save_permissions":
            flags = {}
            for key, _label, _default in PERMISSION_FLAGS:
                flags[key] = 1 if request.form.get("perm_" + key) else 0
            set_setting("permissions", json.dumps(flags))
            flash("权限开关已保存。", "success")
        elif action == "save_points_rules":
            rules = points_rules()
            for key in DEFAULT_POINTS_RULES:
                val = request.form.get("rule_" + key)
                if val is not None:
                    try:
                        rules[key] = max(0, int(val))
                    except (TypeError, ValueError):
                        pass
            set_setting("points_rules", json.dumps(rules))
            flash("积分与经验规则已保存。", "success")
        elif action == "save_picks":
            picks = [x.strip() for x in (request.form.get("point_picks") or "").split(",") if x.strip()]
            featured = [x.strip() for x in (request.form.get("shop_featured") or "").split(",") if x.strip()]
            set_setting("point_picks", json.dumps(picks, ensure_ascii=False))
            set_setting("shop_featured", json.dumps(featured, ensure_ascii=False))
            flash("点数商店推荐已保存。", "success")
        db.commit()
        return redirect(url_for("admin_settings"))

    # 读取数据供模板渲染。
    configured = get_json_setting("home_sections", [])
    all_keys = [k for k, _ in HOME_SECTIONS]
    if not configured:
        configured = all_keys
    sections = []
    for key, label in HOME_SECTIONS:
        sections.append({"key": key, "label": label, "enabled": key in configured,
                         "order": configured.index(key) if key in configured else 99})
    sections.sort(key=lambda s: s["order"])
    theme = get_json_setting("theme", {})
    if not isinstance(theme, dict):
        theme = {}
    flags = get_json_setting("permissions", {})
    rules = points_rules()
    all_items = load_shop_items()
    return render_template(
        "admin/settings.html", sections=sections, theme=theme, flags=flags,
        permission_flags=PERMISSION_FLAGS, rules=rules, default_rules=DEFAULT_POINTS_RULES,
        point_picks=get_setting("point_picks", ""), shop_featured=get_setting("shop_featured", ""),
        all_items=all_items)


@app.route("/admin/users")
@admin_required
def admin_users():
    """处理请求 /admin/users。
    """
    q = (request.args.get("q") or "").strip()
    role = (request.args.get("role") or "").strip()
    sql = ("SELECT u.*, (SELECT COUNT(*) FROM library l WHERE l.user_id=u.id) AS game_count "
           "FROM users u")
    where, args = [], []
    if q:
        where.append("(u.username LIKE ? OR u.nickname LIKE ?)")
        args += ["%" + q + "%", "%" + q + "%"]
    if role == "admin":
        where.append("u.is_admin=1")
    elif role == "banned":
        where.append("u.banned=1")
    elif role == "user":
        where.append("u.is_admin=0 AND u.banned=0")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY u.id"
    users = get_db().execute(sql, args).fetchall()
    total = get_db().execute("SELECT COUNT(*) FROM users").fetchone()[0]
    return render_template("admin/users.html", users=users, q=q, role=role, total=total)


@app.route("/admin/users/create", methods=["POST"])
@admin_required
def admin_user_create():
    """处理请求 /admin/users/create。
    """
    db = get_db()
    username = (request.form.get("username") or "").strip()
    nickname = (request.form.get("nickname") or "").strip()
    password = request.form.get("password") or ""
    points = request.form.get("points", type=int) or 0
    is_admin = 1 if request.form.get("is_admin") else 0
    errors = []
    if not (3 <= len(username) <= 32) or not username.replace("_", "").isalnum():
        errors.append("用户名需为 3-32 位字母、数字或下划线。")
    if len(password) < 6:
        errors.append("密码至少 6 位。")
    if not errors and db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        errors.append("该用户名已被占用。")
    if errors:
        for e in errors:
            flash(e, "error")
        return redirect(url_for("admin_users"))
    db.execute("INSERT INTO users (username,password_hash,nickname,hue,wallet_cents,is_admin) "
               "VALUES (?,?,?,?,?,?)",
               (username, generate_password_hash(password), nickname or username,
                secrets.randbelow(360), max(0, points), is_admin))
    db.commit()
    flash("已创建用户「{}」。".format(nickname or username), "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/users/<int:uid>/points", methods=["POST"])
@admin_required
def admin_user_points(uid):
    """处理请求 /admin/users/<int:uid>/points。
    """
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if user is None:
        abort(404)
    delta = request.form.get("delta", type=int) or 0
    if delta == 0:
        flash("请输入非零点数（正数增加，负数扣减）。", "error")
    else:
        db.execute("UPDATE users SET wallet_cents=MAX(0, wallet_cents+?) WHERE id=?", (delta, uid))
        db.execute("INSERT INTO point_log (user_id, delta, reason) VALUES (?,?,?)",
                   (uid, delta, "管理员调整"))
        db.commit()
        flash("已为「{}」调整 {} 点。".format(user["nickname"], delta), "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/users/<int:uid>/password", methods=["POST"])
@admin_required
def admin_user_password(uid):
    """处理请求 /admin/users/<int:uid>/password。
    """
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if user is None:
        abort(404)
    pw = request.form.get("password") or ""
    if len(pw) < 6:
        flash("新密码至少 6 位。", "error")
    else:
        db.execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(pw), uid))
        db.commit()
        flash("已重置「{}」的密码。".format(user["nickname"]), "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/users/<int:uid>/<action>", methods=["POST"])
@admin_required
def admin_user_action(uid, action):
    """处理请求 /admin/users/<int:uid>/<action>。
    """
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if user is None:
        abort(404)
    if user["id"] == g.user["id"]:
        flash("不能对自己执行该操作。", "error")
    elif action == "promote":
        db.execute("UPDATE users SET is_admin=1 WHERE id=?", (uid,))
        flash("已将「{}」设为管理员。".format(user["nickname"]), "success")
    elif action == "demote":
        db.execute("UPDATE users SET is_admin=0 WHERE id=?", (uid,))
        flash("已取消「{}」的管理员权限。".format(user["nickname"]), "success")
    elif action == "ban":
        db.execute("UPDATE users SET banned=1 WHERE id=?", (uid,))
        flash("已封禁「{}」。".format(user["nickname"]), "success")
    elif action == "unban":
        db.execute("UPDATE users SET banned=0 WHERE id=?", (uid,))
        flash("已解除「{}」的封禁。".format(user["nickname"]), "success")
    else:
        abort(404)
    db.commit()
    return redirect(url_for("admin_users"))


@app.route("/admin/games")
@admin_required
def admin_games():
    """处理请求 /admin/games。
    """
    q = (request.args.get("q") or "").strip()
    filt = (request.args.get("filter") or "").strip()
    status = (request.args.get("status") or "").strip()
    sql = ("SELECT g.*, (g.price_cents*(100-g.discount)/100) AS final_cents, u.username AS owner, "
           "(SELECT COUNT(*) FROM reviews r WHERE r.game_id=g.id) AS review_count, "
           "(SELECT COUNT(*) FROM library l WHERE l.game_id=g.id) AS owner_count "
           "FROM games g LEFT JOIN users u ON u.id=g.owner_id")
    where, args = [], []
    if q:
        where.append("(g.name LIKE ? OR g.developer LIKE ?)")
        args += ["%" + q + "%", "%" + q + "%"]
    if filt == "featured":
        where.append("g.featured=1")
    elif filt == "soon":
        where.append("g.coming_soon=1")
    elif filt == "released":
        where.append("g.coming_soon=0")
    if status in ("pending", "approved", "rejected", "offline", "draft"):
        where.append("g.status=?")
        args.append(status)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY CASE g.status WHEN 'pending' THEN 0 WHEN 'rejected' THEN 1 ELSE 2 END, g.id DESC"
    rows = get_db().execute(sql, args).fetchall()
    games = []
    for r in rows:
        gm = game_view(r)
        gm["review_count"] = r["review_count"]
        gm["owner_count"] = r["owner_count"]
        games.append(gm)
    return render_template("admin/games.html", games=games, q=q, filter=filt, status=status)


@app.route("/admin/developer-reviews")
@admin_required
def admin_developer_reviews():
    """开发者注册审核队列：等待审核的开发者档案。"""
    db = get_db()
    rows = db.execute(
        "SELECT d.*, u.username AS owner_name, u.nickname AS owner_nick "
        "FROM developers d JOIN users u ON u.id=d.owner_id "
        "WHERE d.status='pending' ORDER BY d.id ASC").fetchall()
    devs = []
    for r in rows:
        item = dict(r)
        item["members"] = _developer_members(r["id"])
        devs.append(item)
    rejected = db.execute(
        "SELECT d.*, u.nickname AS owner_nick FROM developers d JOIN users u ON u.id=d.owner_id "
        "WHERE d.status='rejected' ORDER BY d.status_updated_at DESC, d.id DESC LIMIT 20").fetchall()
    return render_template("admin/developer_reviews.html", devs=devs, rejected=rejected,
                           status_labels=DEV_STATUS_LABELS)


@app.route("/admin/developers/<int:did>/<action>", methods=["POST"])
@admin_required
def admin_developer_action(did, action):
    """处理请求 /admin/developers/<int:did>/<action>。
    """
    db = get_db()
    dev = db.execute("SELECT * FROM developers WHERE id=?", (did,)).fetchone()
    if dev is None:
        abort(404)
    if action == "approve":
        if dev["kind"] == "team":
            accepted = db.execute(
                "SELECT COUNT(*) FROM developer_members WHERE developer_id=? AND status='accepted'",
                (did,)).fetchone()[0]
            if accepted < 2:
                flash("团队至少需要 2 名已接受成员，当前 {} 人，不能通过。".format(accepted), "error")
                return redirect(url_for("admin_developer_reviews"))
        db.execute("UPDATE developers SET status='approved', review_note='', "
                   "status_updated_at=datetime('now','localtime') WHERE id=?", (did,))
        flash("已通过开发者注册。", "success")
    elif action == "reject":
        reason = (request.form.get("reason") or "").strip()[:300]
        db.execute("UPDATE developers SET status='rejected', review_note=?, "
                   "status_updated_at=datetime('now','localtime') WHERE id=?", (reason, did))
        flash("已拒绝开发者注册。", "success")
    elif action == "delete":
        db.execute("DELETE FROM developer_members WHERE developer_id=?", (did,))
        db.execute("DELETE FROM developers WHERE id=?", (did,))
        flash("已删除该开发者档案。", "success")
    else:
        abort(404)
    db.commit()
    return redirect(url_for("admin_developer_reviews"))


@app.route("/admin/game-reviews")
@admin_required
def admin_game_reviews():
    """上架审核队列：所有等待审核的应用。"""
    db = get_db()
    rows = db.execute(
        "SELECT g.*, u.username AS owner_name, u.nickname AS owner_nick, "
        "d.kind AS dev_kind, d.oj_id AS dev_oj_id, d.name AS dev_name, "
        "(SELECT COUNT(*) FROM builds b WHERE b.game_id=g.id AND b.stored_name!='') AS pkg_count "
        "FROM games g LEFT JOIN users u ON u.id=g.owner_id "
        "LEFT JOIN developers d ON d.id=g.developer_id "
        "WHERE g.status='pending' ORDER BY g.id ASC").fetchall()
    games = []
    for r in rows:
        gm = game_view(r)
        gm["pkg_count"] = r["pkg_count"]
        gm["owner_nick"] = r["owner_nick"]
        gm["owner_name"] = r["owner_name"]
        gm["dev_kind"] = r["dev_kind"]
        gm["dev_oj_id"] = r["dev_oj_id"]
        gm["dev_name"] = r["dev_name"]
        gm["missing"] = _submit_review_missing(r["id"])
        games.append(gm)
    rejected = db.execute(
        "SELECT g.*, u.nickname AS owner_nick FROM games g LEFT JOIN users u ON u.id=g.owner_id "
        "WHERE g.status='rejected' ORDER BY g.status_updated_at DESC, g.id DESC LIMIT 20").fetchall()
    return render_template("admin/game_reviews.html", games=games,
                           rejected=[game_view(r) for r in rejected])


@app.route("/admin/games/<int:gid>/<action>", methods=["POST"])
@admin_required
def admin_game_action(gid, action):
    """处理请求 /admin/games/<int:gid>/<action>。
    """
    db = get_db()
    game = db.execute("SELECT * FROM games WHERE id=?", (gid,)).fetchone()
    if game is None:
        abort(404)
    if action == "feature":
        db.execute("UPDATE games SET featured=1 WHERE id=?", (gid,))
        flash("已设为精选。", "success")
    elif action == "unfeature":
        db.execute("UPDATE games SET featured=0 WHERE id=?", (gid,))
        flash("已取消精选。", "success")
    elif action == "soon":
        db.execute("UPDATE games SET coming_soon=1 WHERE id=?", (gid,))
        flash("已标记为「即将推出」。", "success")
    elif action == "release":
        db.execute("UPDATE games SET coming_soon=0 WHERE id=?", (gid,))
        flash("已设为「已发行」。", "success")
    elif action == "approve":
        db.execute("UPDATE games SET status='approved', review_note='', "
                   "status_updated_at=datetime('now','localtime') WHERE id=?", (gid,))
        flash("已通过审核并上架。", "success")
        db.commit()
        _write_app_settings(gid)
    elif action == "reject":
        reason = (request.form.get("reason") or "").strip()[:300]
        db.execute("UPDATE games SET status='rejected', review_note=?, "
                   "status_updated_at=datetime('now','localtime') WHERE id=?", (reason, gid))
        flash("已拒绝上架。", "success")
        db.commit()
        _write_app_settings(gid)
    elif action == "offline":
        db.execute("UPDATE games SET status='offline', "
                   "status_updated_at=datetime('now','localtime') WHERE id=?", (gid,))
        flash("已下架，商店中将不再展示。", "success")
        db.commit()
        _write_app_settings(gid)
    elif action == "online":
        db.execute("UPDATE games SET status='approved', "
                   "status_updated_at=datetime('now','localtime') WHERE id=?", (gid,))
        flash("已重新上架。", "success")
        db.commit()
        _write_app_settings(gid)
    elif action == "delete":
        db.execute("DELETE FROM review_votes WHERE review_id IN (SELECT id FROM reviews WHERE game_id=?)", (gid,))
        db.execute("DELETE FROM reviews WHERE game_id=?", (gid,))
        db.execute("DELETE FROM builds WHERE game_id=?", (gid,))
        db.execute("DELETE FROM steam_keys WHERE game_id=?", (gid,))
        db.execute("DELETE FROM wishlist WHERE game_id=?", (gid,))
        db.execute("DELETE FROM library WHERE game_id=?", (gid,))
        db.execute("DELETE FROM games WHERE id=?", (gid,))
        flash("已删除游戏及其关联数据。", "success")
        db.commit()
        return redirect(url_for("admin_games"))
    else:
        abort(404)
    db.commit()
    return redirect(url_for("admin_games"))


@app.route("/admin/reviews")
@admin_required
def admin_reviews():
    """处理请求 /admin/reviews。
    """
    reviews = get_db().execute(
        "SELECT r.*, u.nickname AS unick, g.name AS gname FROM reviews r "
        "JOIN users u ON u.id=r.user_id JOIN games g ON g.id=r.game_id ORDER BY r.id DESC LIMIT 100").fetchall()
    return render_template("admin/reviews.html", reviews=reviews)


@app.route("/admin/reviews/<int:rid>/delete", methods=["POST"])
@admin_required
def admin_review_delete(rid):
    """处理请求 /admin/reviews/<int:rid>/delete。
    """
    db = get_db()
    row = db.execute("SELECT game_id, recommended FROM reviews WHERE id=?", (rid,)).fetchone()
    if row:
        db.execute("DELETE FROM reviews WHERE id=?", (rid,))
        db.execute("UPDATE games SET {0}=MAX({0}-1,0) WHERE id=?".format("positive" if row["recommended"] else "negative"),
                   (row["game_id"],))
        db.commit()
        flash("评测已删除。", "success")
    return redirect(url_for("admin_reviews"))


@app.route("/admin/orders")
@admin_required
def admin_orders():
    """处理请求 /admin/orders。
    """
    orders = get_db().execute(
        "SELECT o.*, u.username, u.nickname FROM orders o JOIN users u ON u.id=o.user_id ORDER BY o.id DESC").fetchall()
    return render_template("admin/orders.html", orders=orders)


@app.route("/admin/keys")
@admin_required
def admin_keys():
    """处理请求 /admin/keys。
    """
    db = get_db()
    game_id = request.args.get("game_id", type=int) or 0
    status = (request.args.get("status") or "").strip()
    sql = "SELECT k.*, g.name AS gname FROM steam_keys k JOIN games g ON g.id=k.game_id"
    where, args = [], []
    if game_id:
        where.append("k.game_id=?")
        args.append(game_id)
    if status in ("available", "used", "revoked"):
        where.append("k.status=?")
        args.append(status)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY k.id DESC LIMIT 300"
    keys = db.execute(sql, args).fetchall()
    games = db.execute("SELECT id, name FROM games ORDER BY name").fetchall()
    counts = dict(
        available=db.execute("SELECT COUNT(*) FROM steam_keys WHERE status='available'").fetchone()[0],
        used=db.execute("SELECT COUNT(*) FROM steam_keys WHERE status='used'").fetchone()[0],
        total=db.execute("SELECT COUNT(*) FROM steam_keys").fetchone()[0],
    )
    return render_template("admin/keys.html", keys=keys, games=games, game_id=game_id,
                           status=status, counts=counts)


@app.route("/admin/keys/generate", methods=["POST"])
@admin_required
def admin_keys_generate():
    """处理请求 /admin/keys/generate。
    """
    db = get_db()
    game_id = request.form.get("game_id", type=int)
    count = request.form.get("count", type=int) or 0
    if not game_id or db.execute("SELECT 1 FROM games WHERE id=?", (game_id,)).fetchone() is None:
        flash("请选择要生成密钥的游戏。", "error")
        return redirect(url_for("admin_keys"))
    if not (1 <= count <= 50):
        flash("一次可以生成 1 到 50 枚密钥。", "error")
        return redirect(url_for("admin_keys", game_id=game_id))
    for _ in range(count):
        key = "YQZX-%s-%s-%s" % tuple(secrets.token_hex(2).upper() for _ in range(3))
        db.execute("INSERT INTO steam_keys (game_id, key) VALUES (?,?)", (game_id, key))
    db.commit()
    flash("已为所选游戏生成 {} 枚密钥。".format(count), "success")
    return redirect(url_for("admin_keys", game_id=game_id))


@app.route("/admin/keys/<int:kid>/<action>", methods=["POST"])
@admin_required
def admin_key_action(kid, action):
    """处理请求 /admin/keys/<int:kid>/<action>。
    """
    db = get_db()
    key = db.execute("SELECT * FROM steam_keys WHERE id=?", (kid,)).fetchone()
    if key is None:
        abort(404)
    if action == "delete":
        db.execute("DELETE FROM steam_keys WHERE id=?", (kid,))
        flash("密钥已删除。", "success")
    elif action == "used":
        db.execute("UPDATE steam_keys SET status='used' WHERE id=?", (kid,))
        flash("已标记为已使用。", "success")
    elif action == "available":
        db.execute("UPDATE steam_keys SET status='available' WHERE id=?", (kid,))
        flash("已恢复为可用。", "success")
    else:
        abort(404)
    db.commit()
    return redirect(url_for("admin_keys"))


# ---------------------------------------------------------------- 站内通知
@app.route("/admin/notices")
@admin_required
def admin_notices():
    """处理请求 /admin/notices。
    """
    rows = get_db().execute(
        "SELECT n.*, (SELECT COUNT(*) FROM notification_reads r WHERE r.notification_id=n.id) AS reads "
        "FROM notifications n ORDER BY n.id DESC").fetchall()
    return render_template("admin/notices.html", notices=rows)


@app.route("/admin/notices/create", methods=["POST"])
@admin_required
def admin_notice_create():
    """处理请求 /admin/notices/create。
    """
    title = (request.form.get("title") or "").strip()[:100]
    body = (request.form.get("body") or "").strip()[:2000]
    if not title or not body:
        flash("通知标题和内容不能为空。", "error")
        return redirect(url_for("admin_notices"))
    db = get_db()
    db.execute("INSERT INTO notifications (title, body, is_active, created_at) VALUES (?,?,1,datetime('now','localtime'))",
               (title, body))
    db.commit()
    flash("通知已发布，用户下次进入网站时会看到弹窗。", "success")
    return redirect(url_for("admin_notices"))


@app.route("/admin/notices/<int:nid>/<action>", methods=["POST"])
@admin_required
def admin_notice_action(nid, action):
    """处理请求 /admin/notices/<int:nid>/<action>。
    """
    db = get_db()
    row = db.execute("SELECT * FROM notifications WHERE id=?", (nid,)).fetchone()
    if row is None:
        abort(404)
    if action == "toggle":
        db.execute("UPDATE notifications SET is_active=? WHERE id=?", (0 if row["is_active"] else 1, nid))
        flash("通知已{}。".format("停用" if row["is_active"] else "启用"), "success")
    elif action == "delete":
        db.execute("DELETE FROM notification_reads WHERE notification_id=?", (nid,))
        db.execute("DELETE FROM notifications WHERE id=?", (nid,))
        flash("通知已删除。", "success")
    else:
        abort(404)
    db.commit()
    return redirect(url_for("admin_notices"))


@app.route("/notices/<int:nid>/read", methods=["POST"])
@login_required
def notice_read(nid):
    """处理请求 /notices/<int:nid>/read。
    """
    db = get_db()
    if not db.execute("SELECT 1 FROM notifications WHERE id=? AND is_active=1", (nid,)).fetchone():
        return jsonify(ok=False), 404
    db.execute("INSERT OR IGNORE INTO notification_reads (user_id, notification_id) VALUES (?,?)",
               (g.user["id"], nid))
    db.commit()
    return jsonify(ok=True)


# ---------------------------------------------------------------- 账号
def _safe_next(default):
    """获取安全的跳转地址，避免开放重定向。
    """
    nxt = request.values.get("next") or ""
    return nxt if nxt.startswith("/") and not nxt.startswith("//") else default


@app.route("/setup", methods=["GET", "POST"])
def setup():
    """首次初始化：创建系统第一个管理员。

    仅当系统中没有管理员时可访问；创建成功后跳转到登录页，之后该页面不再可用。
    """
    if not needs_setup():
        return redirect(url_for("login"))
    error = ""
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        nickname = (request.form.get("nickname") or "").strip() or username
        password = request.form.get("password") or ""
        password2 = request.form.get("password2") or ""
        invite = (request.form.get("invite") or "").strip()

        # 校验账户名：3-32 位字母、数字或下划线。
        if not (3 <= len(username) <= 32) or not username.replace("_", "").isalnum():
            error = "管理员账户名需为 3-32 位字母、数字或下划线。"
        elif len(password) < 8:
            error = "密码至少 8 位，建议使用字母与数字组合。"
        elif password != password2:
            error = "两次输入的密码不一致。"
        elif invite and invite != app.config.get("SETUP_INVITE", ""):
            error = "初始化口令不正确。"
        elif get_db().execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            error = "该账户名已被占用。"
        else:
            db = get_db()
            db.execute(
                "INSERT INTO users (username, password_hash, nickname, hue, wallet_cents, is_admin) "
                "VALUES (?,?,?,?,?,1)",
                (username, generate_password_hash(password), nickname,
                 secrets.randbelow(360), 0))
            db.commit()
            session["uid"] = db.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()["id"]
            flash("初始化完成！管理员账户「{}」已创建。".format(username), "success")
            return redirect(url_for("index"))
    return render_template("setup.html", error=error,
                           username=request.form.get("username", ""),
                           nickname=request.form.get("nickname", ""),
                           has_invite=bool(app.config.get("SETUP_INVITE", "")))


@app.route("/login", methods=["GET", "POST"])
def login():
    """用户登录页与登录处理。
    """
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        user = get_db().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if user is None or not check_password_hash(user["password_hash"], request.form.get("password") or ""):
            flash("请检查您的密码和帐户名称并重试。", "error")
            return render_template("login.html", username=username)
        if user["banned"]:
            flash("该帐户已被封禁。", "error")
            return render_template("login.html", username=username)
        session["uid"] = user["id"]
        # 每日首次登录奖励：+100 点、+100 经验（按日期去重）。
        db = get_db()
        today = date.today().isoformat()
        if db.execute("SELECT 1 FROM login_rewards WHERE user_id=? AND reward_date=?",
                      (user["id"], today)).fetchone() is None:
            db.execute("INSERT INTO login_rewards (user_id, reward_date) VALUES (?,?)", (user["id"], today))
            rules = points_rules()
            add_points(db, user["id"], rules["login"], "每日登录")
            add_exp(db, user["id"], rules["exp_login"], "每日登录")
            db.execute("UPDATE users SET last_login_date=? WHERE id=?", (today, user["id"]))
            db.commit()
        flash("欢迎回来，{}！".format(user["nickname"]), "success")
        return redirect(_safe_next(url_for("index")))
    return render_template("login.html", username="")


@app.route("/register", methods=["GET", "POST"])
def register():
    """用户注册页与注册处理。
    """
    if not permission_enabled("registration"):
        flash("管理员已关闭用户注册。", "info")
        return redirect(url_for("index"))
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        errors = []
        if not (3 <= len(username) <= 32) or not username.replace("_", "").isalnum():
            errors.append("帐户名称需为 3-32 位字母、数字或下划线。")
        if len(password) < 6:
            errors.append("密码至少 6 位。")
        if password != request.form.get("password2"):
            errors.append("两次输入的密码不一致。")
        if not request.form.get("agree"):
            errors.append("请同意用户协议。")
        db = get_db()
        if not errors and db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            errors.append("该帐户名称已被占用。")
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("register.html", username=username)
        cur = db.execute("INSERT INTO users (username, password_hash, nickname, hue, wallet_cents) VALUES (?,?,?,?,?)",
                         (username, generate_password_hash(password), username, secrets.randbelow(360), 0))
        db.commit()
        session["uid"] = cur.lastrowid
        flash("注册成功！新账户从 0 点开始，每天可在点数账户签到领取 100 点。", "success")
        return redirect(_safe_next(url_for("index")))
    return render_template("register.html", username="")


@app.route("/logout", methods=["POST"])
def logout():
    """退出登录。
    """
    session.pop("uid", None)
    return redirect(url_for("index"))


@app.errorhandler(403)
def forbidden(_e):
    """403 错误页。
    """
    return render_template("error.html", code=403, message="你没有权限访问该页面。"), 403


@app.errorhandler(404)
def not_found(_e):
    """404 错误页。
    """
    return render_template("error.html", code=404, message="抱歉！处理您的请求时发生了错误：找不到该页面。"), 404


@app.errorhandler(400)
def bad_request(e):
    """400 错误页。
    """
    return render_template("error.html", code=400, message=getattr(e, "description", "请求无效。")), 400


@app.errorhandler(413)
def too_large(_e):
    """413 上传过大错误页。
    """
    flash("上传内容过大。版本包单个文件上限为 2GB，图片与视频请参考各自的大小限制。", "error")
    return redirect(request.referrer or url_for("partner_dashboard"))


@app.cli.command("init-db")
def init_db_command():
    """重置数据库并写入种子数据。"""
    init_db(app.config["DATABASE"], force=True)
    print("数据库已重置：", app.config["DATABASE"])


init_db(app.config["DATABASE"])

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=True)
