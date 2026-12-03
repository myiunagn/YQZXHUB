"""SQLite 数据层：建表、连接管理、初始化种子数据。"""
import json
import os
import sqlite3

from flask import g, current_app

SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    short_desc TEXT NOT NULL,
    about TEXT NOT NULL,
    developer TEXT NOT NULL,
    publisher TEXT NOT NULL,
    owner_id INTEGER,
    release_date TEXT NOT NULL,
    coming_soon INTEGER NOT NULL DEFAULT 0,
    price_cents INTEGER NOT NULL,
    discount INTEGER NOT NULL DEFAULT 0,
    tags TEXT NOT NULL,
    hue INTEGER NOT NULL,
    featured INTEGER NOT NULL DEFAULT 0,
    positive INTEGER NOT NULL DEFAULT 0,
    negative INTEGER NOT NULL DEFAULT 0,
    sales INTEGER NOT NULL DEFAULT 0,
    os TEXT NOT NULL DEFAULT 'win',
    languages TEXT NOT NULL,
    features TEXT NOT NULL,
    min_req TEXT NOT NULL,
    rec_req TEXT NOT NULL,
    product_type TEXT NOT NULL DEFAULT 'game',
    developer_id INTEGER,
    current_build_id INTEGER,
    status TEXT NOT NULL DEFAULT 'approved',
    review_note TEXT NOT NULL DEFAULT '',
    status_updated_at TEXT NOT NULL DEFAULT '',
    logo_mode TEXT NOT NULL DEFAULT 'text',
    logo_text TEXT NOT NULL DEFAULT '',
    logo_size INTEGER NOT NULL DEFAULT 40,
    logo_x INTEGER NOT NULL DEFAULT 6,
    logo_y INTEGER NOT NULL DEFAULT 55
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    nickname TEXT NOT NULL,
    bio TEXT NOT NULL DEFAULT '',
    hue INTEGER NOT NULL DEFAULT 200,
    wallet_cents INTEGER NOT NULL DEFAULT 0,
    is_admin INTEGER NOT NULL DEFAULT 0,
    banned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    last_seen TEXT,
    frame TEXT NOT NULL DEFAULT '',
    background TEXT NOT NULL DEFAULT '',
    avatar TEXT NOT NULL DEFAULT '',
    equip_tx TEXT NOT NULL DEFAULT '',
    equip_zybg TEXT NOT NULL DEFAULT '',
    equip_bq TEXT NOT NULL DEFAULT '',
    equip_txk TEXT NOT NULL DEFAULT '',
    exp INTEGER NOT NULL DEFAULT 0,
    level INTEGER NOT NULL DEFAULT 1,
    signin_streak INTEGER NOT NULL DEFAULT 0,
    last_signin_date TEXT NOT NULL DEFAULT '',
    last_login_date TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS wishlist (
    user_id INTEGER NOT NULL,
    game_id INTEGER NOT NULL,
    added_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (user_id, game_id)
);
CREATE TABLE IF NOT EXISTS friends (
    user_id INTEGER NOT NULL,
    friend_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (user_id, friend_id)
);
CREATE TABLE IF NOT EXISTS friend_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_id INTEGER NOT NULL,
    to_id INTEGER NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    acted_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_friend_requests_to ON friend_requests(to_id, status);
CREATE INDEX IF NOT EXISTS idx_friend_requests_from ON friend_requests(from_id, status);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sender_id INTEGER NOT NULL,
    recipient_id INTEGER NOT NULL,
    body TEXT NOT NULL,
    read_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS client_presence (
    user_id INTEGER PRIMARY KEY,
    last_seen TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'online',
    appid INTEGER,
    game_name TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS friend_activities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    appid INTEGER,
    game_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_messages_pair ON messages(sender_id, recipient_id, id);
CREATE INDEX IF NOT EXISTS idx_friend_activities_user ON friend_activities(user_id, id);
CREATE TABLE IF NOT EXISTS library (
    user_id INTEGER NOT NULL,
    game_id INTEGER NOT NULL,
    purchased_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    playtime_min INTEGER NOT NULL DEFAULT 0,
    last_played TEXT,
    installed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, game_id)
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    total_cents INTEGER NOT NULL,
    items TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    game_id INTEGER NOT NULL,
    recommended INTEGER NOT NULL,
    body TEXT NOT NULL,
    helpful INTEGER NOT NULL DEFAULT 0,
    funny INTEGER NOT NULL DEFAULT 0,
    developer_reply TEXT NOT NULL DEFAULT '',
    replied_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (user_id, game_id)
);
CREATE TABLE IF NOT EXISTS review_votes (
    user_id INTEGER NOT NULL,
    review_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY (user_id, review_id, kind)
);
CREATE TABLE IF NOT EXISTS builds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id INTEGER NOT NULL,
    version TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'default',
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'published',
    install_method TEXT NOT NULL DEFAULT 'archive',
    installer_args TEXT NOT NULL DEFAULT '',
    launch_exe TEXT NOT NULL DEFAULT '',
    rollout_percent INTEGER NOT NULL DEFAULT 100,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS steam_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'available',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS point_items (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    description TEXT NOT NULL,
    cost INTEGER NOT NULL,
    hue INTEGER NOT NULL,
    featured INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS point_inventory (
    user_id INTEGER NOT NULL,
    item_id INTEGER NOT NULL,
    acquired_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (user_id, item_id)
);
-- 点数商店物品（开发者/管理员添加，开发者提交需审核）
CREATE TABLE IF NOT EXISTS shop_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'avatar',
    category TEXT NOT NULL DEFAULT '',
    image_url TEXT NOT NULL DEFAULT '',
    price INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'approved',
    submitter_id INTEGER,
    review_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    reviewed_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_shop_items_status ON shop_items(status, category);
CREATE TABLE IF NOT EXISTS point_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    delta INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS background_owns (
    user_id INTEGER NOT NULL,
    bg_id TEXT NOT NULL,
    acquired_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (user_id, bg_id)
);
CREATE TABLE IF NOT EXISTS token_owns (
    user_id INTEGER NOT NULL,
    folder TEXT NOT NULL,
    item_id TEXT NOT NULL,
    acquired_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (user_id, folder, item_id)
);
CREATE INDEX IF NOT EXISTS idx_token_owns_user ON token_owns(user_id, folder);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS notification_reads (
    user_id INTEGER NOT NULL,
    notification_id INTEGER NOT NULL,
    read_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (user_id, notification_id)
);
CREATE TABLE IF NOT EXISTS developer_announcements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id INTEGER NOT NULL,
    developer_id INTEGER,
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'update',
    is_published INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    published_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_dev_ann_game ON developer_announcements(game_id, is_published);
CREATE TABLE IF NOT EXISTS promotions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    blurb TEXT NOT NULL DEFAULT '',
    discount INTEGER NOT NULL DEFAULT 0,
    placement TEXT NOT NULL DEFAULT 'specials',
    starts_on TEXT NOT NULL,
    ends_on TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id INTEGER,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS topic_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS guides (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS game_media (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    filename TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS developers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    review_note TEXT NOT NULL DEFAULT '',
    oj_id TEXT NOT NULL DEFAULT '',
    status_updated_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS developer_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    developer_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    acted_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_dev_members_dev ON developer_members(developer_id);
CREATE INDEX IF NOT EXISTS idx_dev_members_user ON developer_members(user_id, status);
CREATE TABLE IF NOT EXISTS sdk_settings (
    game_id INTEGER PRIMARY KEY,
    api_key TEXT NOT NULL,
    install_method TEXT NOT NULL DEFAULT 'archive',
    install_dir TEXT NOT NULL DEFAULT '',
    launch_exe TEXT NOT NULL DEFAULT '',
    launch_args TEXT NOT NULL DEFAULT '',
    installer_args TEXT NOT NULL DEFAULT '',
    prereq TEXT NOT NULL DEFAULT '',
    cloud_enabled INTEGER NOT NULL DEFAULT 1,
    cloud_quota INTEGER NOT NULL DEFAULT 10485760,
    cloud_root TEXT NOT NULL DEFAULT 'saves',
    save_dir TEXT NOT NULL DEFAULT '',
    save_paths TEXT NOT NULL DEFAULT '',
    save_mode TEXT NOT NULL DEFAULT 'both'
);
CREATE TABLE IF NOT EXISTS cloud_saves (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    body BLOB NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (game_id, user_id, name)
);
-- 云存档版本历史：每次 PUT 覆盖前保留旧版本，支持回滚
CREATE TABLE IF NOT EXISTS cloud_save_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    version INTEGER NOT NULL,
    body BLOB NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (game_id, user_id, name, version)
);
CREATE INDEX IF NOT EXISTS idx_cloud_ver ON cloud_save_versions(game_id, user_id, name, version);
CREATE TABLE IF NOT EXISTS client_tokens (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    game_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS account_tokens (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS web_tickets (
    ticket TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS workshop_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    hue INTEGER NOT NULL DEFAULT 200,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS chat_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    owner_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS group_members (
    group_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    joined_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (group_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_group_members_user ON group_members(user_id);
CREATE TABLE IF NOT EXISTS group_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL,
    sender_id INTEGER NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_group_messages_group ON group_messages(group_id, id);

-- 经验值流水：记录每次经验增减（评论/社区/签到/下载等来源）
CREATE TABLE IF NOT EXISTS exp_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    delta INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_exp_log_user ON exp_log(user_id, id);
-- 每日登录点数奖励：每天首次登录 +100 点，用日期去重
CREATE TABLE IF NOT EXISTS login_rewards (
    user_id INTEGER NOT NULL,
    reward_date TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (user_id, reward_date)
);
-- 站点设置：页面布局（板块显隐与排序）、视觉样式、权限开关、点数商店推荐
CREATE TABLE IF NOT EXISTS site_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
-- 成就定义：开发者为应用配置成就
CREATE TABLE IF NOT EXISTS achievements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id INTEGER NOT NULL,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    icon TEXT NOT NULL DEFAULT '',
    points INTEGER NOT NULL DEFAULT 0,
    exp INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'approved',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (game_id, code)
);
CREATE INDEX IF NOT EXISTS idx_achievements_game ON achievements(game_id, status);
-- 用户已解锁的成就
CREATE TABLE IF NOT EXISTS user_achievements (
    user_id INTEGER NOT NULL,
    achievement_id INTEGER NOT NULL,
    unlocked_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (user_id, achievement_id)
);
-- 应用共享：把某个应用授权给其他开发者/团队协作者管理
CREATE TABLE IF NOT EXISTS game_shares (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL DEFAULT 'editor',
    status TEXT NOT NULL DEFAULT 'accepted',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (game_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_game_shares_game ON game_shares(game_id);
CREATE INDEX IF NOT EXISTS idx_game_shares_user ON game_shares(user_id, status);
"""


def get_db():
    """Get db。
    """
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(_exc=None):
    """Close db。
    """
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(path, force=False):
    """建表并为旧库补齐新增字段。

    注意：不再写入默认管理员或点数商店种子物品。
    首次启动由 /setup 引导页创建初始管理员，商店物品由开发者/管理员后续添加。
    """
    if force and os.path.exists(path):
        os.remove(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
    if "is_admin" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
    if "banned" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN banned INTEGER NOT NULL DEFAULT 0")
    if "last_seen" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN last_seen TEXT")
    if "frame" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN frame TEXT NOT NULL DEFAULT ''")
    if "background" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN background TEXT NOT NULL DEFAULT ''")
    if "avatar" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN avatar TEXT NOT NULL DEFAULT ''")
    for field in ("equip_tx", "equip_zybg", "equip_bq", "equip_txk"):
        if field not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN {} TEXT NOT NULL DEFAULT ''".format(field))
    # 等级/经验/签到字段（旧库迁移）
    if "exp" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN exp INTEGER NOT NULL DEFAULT 0")
    if "level" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN level INTEGER NOT NULL DEFAULT 1")
    if "signin_streak" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN signin_streak INTEGER NOT NULL DEFAULT 0")
    if "last_signin_date" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN last_signin_date TEXT NOT NULL DEFAULT ''")
    if "last_login_date" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN last_login_date TEXT NOT NULL DEFAULT ''")
    bcols = {r[1] for r in conn.execute("PRAGMA table_info(builds)")}
    if "filename" not in bcols:
        conn.execute("ALTER TABLE builds ADD COLUMN filename TEXT NOT NULL DEFAULT ''")
    if "filesize" not in bcols:
        conn.execute("ALTER TABLE builds ADD COLUMN filesize INTEGER NOT NULL DEFAULT 0")
    if "stored_name" not in bcols:
        conn.execute("ALTER TABLE builds ADD COLUMN stored_name TEXT NOT NULL DEFAULT ''")
    new_build_methods = False
    if "install_method" not in bcols:
        conn.execute("ALTER TABLE builds ADD COLUMN install_method TEXT NOT NULL DEFAULT 'archive'")
        new_build_methods = True
    if "installer_args" not in bcols:
        conn.execute("ALTER TABLE builds ADD COLUMN installer_args TEXT NOT NULL DEFAULT ''")
        new_build_methods = True
    if "launch_exe" not in bcols:
        conn.execute("ALTER TABLE builds ADD COLUMN launch_exe TEXT NOT NULL DEFAULT ''")
        new_build_methods = True
    gcols = {r[1] for r in conn.execute("PRAGMA table_info(games)")}
    if "product_type" not in gcols:
        conn.execute("ALTER TABLE games ADD COLUMN product_type TEXT NOT NULL DEFAULT 'game'")
    scols = {r[1] for r in conn.execute("PRAGMA table_info(sdk_settings)")}
    if "save_dir" not in scols:
        conn.execute("ALTER TABLE sdk_settings ADD COLUMN save_dir TEXT NOT NULL DEFAULT ''")
    if "installer_args" not in scols:
        conn.execute("ALTER TABLE sdk_settings ADD COLUMN installer_args TEXT NOT NULL DEFAULT ''")
    if "save_paths" not in scols:
        conn.execute("ALTER TABLE sdk_settings ADD COLUMN save_paths TEXT NOT NULL DEFAULT ''")
    if "save_mode" not in scols:
        conn.execute("ALTER TABLE sdk_settings ADD COLUMN save_mode TEXT NOT NULL DEFAULT 'both'")
    rcols = {r[1] for r in conn.execute("PRAGMA table_info(reviews)")}
    if "developer_reply" not in rcols:
        conn.execute("ALTER TABLE reviews ADD COLUMN developer_reply TEXT NOT NULL DEFAULT ''")
    if "replied_at" not in rcols:
        conn.execute("ALTER TABLE reviews ADD COLUMN replied_at TEXT NOT NULL DEFAULT ''")
    if "rollout_percent" not in bcols:
        conn.execute("ALTER TABLE builds ADD COLUMN rollout_percent INTEGER NOT NULL DEFAULT 100")
    if "developer_id" not in gcols and "developer_id" not in {r[1] for r in conn.execute("PRAGMA table_info(games)")}:
        conn.execute("ALTER TABLE games ADD COLUMN developer_id INTEGER")
    if "current_build_id" not in gcols:
        conn.execute("ALTER TABLE games ADD COLUMN current_build_id INTEGER")
    if "status" not in gcols:
        conn.execute("ALTER TABLE games ADD COLUMN status TEXT NOT NULL DEFAULT 'approved'")
    if "review_note" not in gcols:
        conn.execute("ALTER TABLE games ADD COLUMN review_note TEXT NOT NULL DEFAULT ''")
    if "status_updated_at" not in gcols:
        conn.execute("ALTER TABLE games ADD COLUMN status_updated_at TEXT NOT NULL DEFAULT ''")
    if "logo_mode" not in gcols:
        conn.execute("ALTER TABLE games ADD COLUMN logo_mode TEXT NOT NULL DEFAULT 'text'")
    if "logo_text" not in gcols:
        conn.execute("ALTER TABLE games ADD COLUMN logo_text TEXT NOT NULL DEFAULT ''")
    if "logo_size" not in gcols:
        conn.execute("ALTER TABLE games ADD COLUMN logo_size INTEGER NOT NULL DEFAULT 40")
    if "logo_x" not in gcols:
        conn.execute("ALTER TABLE games ADD COLUMN logo_x INTEGER NOT NULL DEFAULT 6")
    if "logo_y" not in gcols:
        conn.execute("ALTER TABLE games ADD COLUMN logo_y INTEGER NOT NULL DEFAULT 55")
    dcols = {r[1] for r in conn.execute("PRAGMA table_info(developers)")}
    if "status" not in dcols:
        conn.execute("ALTER TABLE developers ADD COLUMN status TEXT NOT NULL DEFAULT 'approved'")
    if "review_note" not in dcols:
        conn.execute("ALTER TABLE developers ADD COLUMN review_note TEXT NOT NULL DEFAULT ''")
    if "oj_id" not in dcols:
        conn.execute("ALTER TABLE developers ADD COLUMN oj_id TEXT NOT NULL DEFAULT ''")
    if "status_updated_at" not in dcols:
        conn.execute("ALTER TABLE developers ADD COLUMN status_updated_at TEXT NOT NULL DEFAULT ''")
    # 旧数据迁移：已有的开发者身份一律视为已通过审核。
    conn.execute(
        "UPDATE developers SET status='approved', "
        "status_updated_at=datetime('now','localtime') "
        "WHERE status NOT IN ('approved','rejected') OR status_updated_at=''")
    # 已通过审核的开发者，其发起人补一条已接受的成员记录。
    for dev in conn.execute(
            "SELECT id, owner_id, kind FROM developers WHERE status='approved'").fetchall():
        conn.execute(
            "INSERT OR IGNORE INTO developer_members (developer_id, user_id, role, status, acted_at) "
            "VALUES (?,?,?, 'accepted', datetime('now','localtime'))",
            (dev["id"], dev["owner_id"], "owner"))
    for owner in conn.execute("SELECT DISTINCT owner_id FROM games WHERE owner_id IS NOT NULL"):
        uid = owner[0]
        has_individual = conn.execute(
            "SELECT id FROM developers WHERE owner_id=? AND kind='individual'", (uid,)).fetchone()
        if has_individual is None:
            user = conn.execute("SELECT nickname FROM users WHERE id=?", (uid,)).fetchone()
            label = user[0] if user else "个人开发者"
            conn.execute(
                "INSERT INTO developers (owner_id, kind, name, status, status_updated_at) "
                "VALUES (?,?,?, 'approved', datetime('now','localtime'))",
                (uid, "individual", label))
        dev = conn.execute(
            "SELECT id, name FROM developers WHERE owner_id=? AND kind='individual' ORDER BY id LIMIT 1",
            (uid,)).fetchone()
        if dev:
            conn.execute(
                "UPDATE games SET developer_id=? WHERE owner_id=? AND developer_id IS NULL",
                (dev[0], uid))
            conn.execute(
                "INSERT OR IGNORE INTO developer_members (developer_id, user_id, role, status, acted_at) "
                "VALUES (?,?,?, 'accepted', datetime('now','localtime'))",
                (dev[0], uid, "owner"))
    conn.execute("UPDATE games SET price_cents=0, discount=0")
    conn.execute(
        "UPDATE promotions SET discount=0, blurb=? WHERE blurb LIKE '%折扣已写进商店页%'",
        ("首页展示。作品免费获取，点数只用于装饰。",))
    # 云存档：默认给尚未配置过存档方式的旧应用开启（新库本就是 1），尊重开发者手动关闭的选择。
    # 通过 save_mode 是否为空判断旧记录，迁移后统一为 both。
    conn.execute("UPDATE sdk_settings SET save_mode='both' WHERE save_mode='' OR save_mode IS NULL")
    conn.execute("UPDATE sdk_settings SET install_method='archive' WHERE install_method IN ('folder', '')")
    conn.execute("UPDATE sdk_settings SET install_method='other' WHERE install_method IN ('portable', 'executable', 'custom')")
    conn.execute("UPDATE sdk_settings SET install_method='archive' WHERE install_method NOT IN ('archive', 'installer', 'other')")
    if new_build_methods:
        conn.execute(
            "UPDATE builds SET "
            "install_method=COALESCE((SELECT s.install_method FROM sdk_settings s WHERE s.game_id=builds.game_id), 'archive'), "
            "installer_args=COALESCE((SELECT s.installer_args FROM sdk_settings s WHERE s.game_id=builds.game_id), ''), "
            "launch_exe=COALESCE((SELECT s.launch_exe FROM sdk_settings s WHERE s.game_id=builds.game_id), '')")
    # 站点默认设置（只写入缺失的键，管理员后续可改）。
    defaults = {
        "home_sections": "",       # 首页板块显隐与排序，空表示用默认顺序
        "theme": "",               # 视觉样式覆盖（accent/radius 等），空表示默认黑白灰
        "permissions": "",         # 权限开关 JSON，空表示全部按默认开启
        "point_picks": "",         # 商店首页点数精选（物品 code 列表）
        "shop_featured": "",       # 点数商店页顶部推荐（物品 code 列表）
    }
    for key, value in defaults.items():
        conn.execute("INSERT OR IGNORE INTO site_settings (key, value) VALUES (?,?)", (key, value))
    # 不再自动写入种子数据：管理员通过 /setup 创建，商店物品由用户自行添加。
    conn.commit()
    conn.close()
