# YQZXHUB NEXT

视觉复刻公开数字商店的信息架构（精选轮播、折扣、分类、新品/热销标签页），内容、品牌和结算都换成 YQZXHUB NEXT。没有抓取原站脚本、样式或图片；封面与截图由开发者在门户上传（未上传时显示占位图），点数商店商品图由服务端内联 SVG 生成。

- 复杂度：L2 内容站。模式：视觉复刻 + 内容替换。
- 货币已去掉。游戏标价、购物车、订单和开发者定价都用点数。
- 点数商店：`/points/shop`。分类为个人资料背景、头像边框、表情、迷你个人资料、动画贴纸。
- 点数来源：新账户初始 0 点；每天签到（网页点数账户或客户端顶栏「签到」）获得 100 点，撰写评测每次 80 点。没有充值。等级 = 1 + 游戏数/2 + 评测数，等级标志为纯色卡片「LV.N」，每级颜色不同（15 色循环）。
- 运行：`venv\Scripts\python app.py`，打开 http://127.0.0.1:5000/
- 初始化与账号：默认管理员 `admin`（密码 `Zly090408@`，登录后可在个人中心修改）。`db.init_db` 不再写入演示用户、演示游戏、社区或好友数据，只在用户表为空时创建管理员；点数商店保留基础商品目录。
- 客户端：`client\start.bat`。内置 Electron 22（Chromium 108，最后一个支持 Windows 7 的版本）窗口，不再用 IE/mshta。顶栏是商店/库/社区、下载、好友和账号菜单；客户端目录的 `seting.json` 存放目标服务器地址（启动时读取，设置里修改也会写回这里）。库页面按 Steam 客户端布局：左侧深色胶囊卡片列表（封面 + 游戏名 + 游玩时长/状态 + 已安装角标），右侧是 Steam 风格游戏页（头图、开始游戏、总时数/最后游玩、游戏概览/最近动态、游戏详情卡）。顶栏显示纯色等级卡片「LV.N」与点数余额。商店页直接嵌入网页商店（`/client-login` 用一次性 ticket 复用客户端登录）。客户端数据跟着客户端目录走：`yqzxapp/downloading/<appid>`、`yqzxapp/common/<appid>`、`user/save/<用户编号>/<游戏ID>`、`config/`、`logs/`；`yqzxapp/appmanifest_<AppID>.acf` 记录安装状态，下载可断点续传。商店连不上时只能启动已经安装的游戏。
- 客户端离线登录与注册：服务器连不上时，登录会自动尝试本地离线账户；登录卡片可切换「注册新账户」模式，离线时注册到本地 `config/offlineusers.json`（密码只存盐化 SHA-256 哈希，初始 0 点，每天可离线签到 100 点）。离线账户登录后只能启动已安装游戏，下次启动客户端自动离线登录。在线时注册/签到直接走后端 `/api/client/v1/register`、`/api/client/v1/points/claim`。
- 自动存档：每个游戏在 `user/save/<用户编号>/<游戏ID>/current/` 存一份；开始游戏时替换到游戏存档目录（默认 `<游戏目录>/saves`，目录不存在会自动创建），退出游戏后自动复制回来。手动备份/恢复、修改路径收在每个游戏右侧「自动存档 → 存档设置」里；备份路径支持 `%APPDATA%` 等环境变量。
- 客户端安装方式：`archive` 直接解压 zip；`installer` 下载后静默运行安装程序（`{install_dir}` 会替换为安装目录，MSI 自动追加 `/qn /norestart` 和 `INSTALLDIR`，安装程序需要管理员权限时用 PowerShell `RunAs` 提权重试），完成后校验启动程序是否存在；`other` 把下载文件原样复制到安装目录。解压按 zip 中央目录读取，支持使用数据描述符的 zip。安装类型、安装参数和启动程序使用当前选中版本（商店版本）的值，旧版本缺字段时回退到 `sdk_settings`。库页面「游戏详情」会显示安装方式。
- 断点续传：下载偏移量大于等于构建大小时，客户端会删除 `.partial` 从头下载；服务端返回 416（Range 越界）时也会自动重下，不再报「下载失败416」。
- 客户端登录页使用商店登录页背景（`static/images/lr_1.png`，打包为 `ui/login-bg.jpg`），已去掉说明文字；必须勾选「用户协议」才能登录，未登录时点「注册」或「用户协议」会在系统浏览器打开 `/register` 和 `/terms`。
- 客户端商店以 `?embed=1` 加载：服务端会话记住该标记后隐藏网站顶部栏、商店导航和页脚，只显示商店内容，客户端自己的 Steam 顶栏保留。底部下载条显示当前下载名称、状态、速度、剩余时间、大小和百分比，可直接暂停/继续，点击进入下载页。
- 客户端商店游戏页在嵌入模式下：已拥有且有构建的游戏，未安装显示「下载到客户端」、已安装显示「开始游戏」、运行中显示「退出游戏」，并始终显示「网页下载」；「下载到客户端」通过 `client_port` 调用本机客户端 `/api/apps/<id>/install`，本机服务只对本机商店来源开放 CORS。未拥有时只显示「添加到库」和「网页下载」；没有正式构建时显示「暂无下载」，开发者会看到去版本管理上传的链接。
- 客户端社区也直接嵌入网站 `/community`（同样带 `embed=1`），与商店共用一个 Chromium 页面；游戏页的「查看社区」会带上 `gid` 打开对应游戏社区。
- 聊天改为独立窗口：顶栏「好友」或消息提示会 `window.open('?chat=1&uid=…')`，Electron 主进程允许该地址并创建 800×580 独立窗口；聊天窗口只显示好友列表和会话（隐藏客户端顶栏），窗口标题显示好友昵称。
- 好友与聊天：顶栏「好友」打开 Steam 风格浮窗，支持多会话标签、未读角标、正在玩什么、好友动态与上线提示。客户端每 20 秒向后端 `POST /api/client/v1/presence` 报一次在线状态，开始/退出游戏时立即上报；`GET /api/client/v1/social` 返回好友在线状态、最近消息和动态，`/api/client/v1/social/thread/<uid>` 读写私信。动态只对好友可见。
- 头像框与全站背景：管理员默认紫色头像框（`static/images/txk_rz_z.png`），开发者默认蓝色（`txk_rz_l.png`），两者兼具时管理员优先。个人主页的「主页个性化」可切换头像框与已拥有的背景。全站背景（应用于商店、库、聊天等所有界面的页面背景）由 `static/images/token/bg/bg.json` 管理（`price` 为点数，0 为免费），图片放在同目录；在点数商店「全站背景」分类领取/兑换后自动装备。
- 网页个人主页按 Steam 资料页布局：头像 + 等级徽章、左侧「个人资料 / 好友 / 徽章」栏，右侧「最近游戏 / 最近评测 / 愿望单」展示与（本人）「精选展示 · 个性化」。个人主页与编辑页已合并：`/profile/edit` 同时显示完整资料展示、个性化面板和编辑表单（保存后留在本页），支持上传自定义头像（PNG/JPG/GIF/WEBP，≤4MB，自动缩放到 256px，存 `uploads/avatars/<uid>.png`，Pillow 处理）与恢复默认头像；`/profile/<用户名>` 为公开只读视图。网页右下角不再显示好友浮窗，好友入口在顶栏「好友」，聊天入口为顶栏「聊天」。
- 网页好友与聊天分开：顶栏「好友」（/friends）负责好友列表、发送/同意/拒绝/撤回好友申请（申请制，对方同意后才成为好友），待处理申请在导航显示红色角标；「聊天」（/chat）只负责聊天：左侧好友按「游戏中 / 在线 / 离线」分组、搜索、未读角标；右侧多会话标签页、好友状态（正在玩什么）、气泡消息、回车发送（Shift+Enter 换行）、5 秒轮询。在线状态结合网页活跃与客户端 `/api/client/v1/presence`。个人主页也提供「加好友 / 发消息」入口。
- 管理后台（/admin）：仪表盘含今日注册 / 订单 / 流水、近 10 分钟在线、待处理好友申请、近 7 天趋势与最近评测；用户管理支持搜索与角色筛选、新建用户、调整点数、重置密码、管理员 / 封禁操作；游戏管理支持搜索与状态筛选、精选与「即将推出」切换；密钥审计支持批量生成、按游戏 / 状态筛选、标记使用与删除；新增站内通知（发布 / 启停 / 删除），已登录用户进入网站时弹窗提示并可标记已读（存 `notifications` / `notification_reads` 表）。
- 美术素材改为上传制：`art.py` 的自动绘制已停用（模块保留但不再被导入）。未上传封面/截图时 `/art/<appid>/<kind>.svg` 返回固定占位 SVG；头像默认字母头像、分类色块、点数物品图改为 `app.py` 内联生成。商店页面新增「应用图标与游戏 Logo」：可上传应用图标（`game_media.kind='icon'`，`/icon/<appid>.svg` 展示）和 Logo 图片（`kind='logo'`）；Logo 也可直接用文字，支持大小（10–100）与水平/垂直位置百分比，保存在 `games.logo_mode / logo_text / logo_size / logo_x / logo_y`，商店页头图按设置叠加显示，编辑页带实时预览；同步写入 settings.json 的 `website.logo`。
- 游戏上架审核：`games.status` 取 `draft / pending / approved / rejected / offline`（旧数据迁移为 approved）。新建应用为草稿；开发者在商店页面「提交审核」（需名称与简短介绍），状态变 `pending`；管理员在「上架审核」（/admin/game-reviews，侧边栏带待审数量）通过 / 拒绝（原因写 `review_note` 并反馈给开发者）。商店查询（首页、搜索、客户端 API）默认只返回 `approved`；非上架游戏的商店页仅拥有者和管理员可预览；管理员还可对已上架游戏下架 / 重新上架。状态变化同步写入 `settings.json` 的 `website.status / review_note`。
- 开发者门户「版本管理」（/partner/app/&lt;appid&gt;/builds，仿 TapTap 开发者中心）：负责文件包的版本管理与上传。上传项为版本号 + 渠道 + 安装类型 + 静默安装参数 + 启动程序 + 文件包，单个文件上限 2GB，XHR 实时上传进度条；安装类型、安装参数和启动程序按版本写入 `builds` 表，每个版本可以选择不同方式。存档位置仍在 YQZXWORK 页面维护（应用级），版本管理页显示存档位置摘要和每个版本的安装方式、启动程序。上传走 XHR 时服务端返回 JSON，校验错误直接显示在上传区，成功后才刷新版本列表。上传时按本版本的安装类型校验：压缩包只接受 zip 并检查有效性、`..`/绝对路径、包内可执行文件；静默安装接受 exe/msi/bat/cmd 且参数必填；其他文件不解压不检查。安装位置固定为 `yqzxapp/common/&lt;appid&gt;`。按版本号 / 渠道（正式 / 测试 / 内测草稿）/ 状态（已发布 / 草稿）列出，支持发布、转草稿、下载、删除。客户端把 `save_dir` 作为默认存档位置（玩家在库页面仍可覆盖）。「商店页面」新增「商店版本」：从版本管理里选择一个文件包上架（写 `games.current_build_id`），客户端按该版本的安装类型执行，也可取消指定回退到最新已发布版本。文件包与商店信息同步写入 `uploads/apps/&lt;appid&gt;/settings.json`（`GET /partner/app/&lt;appid&gt;/settings.json` 可查看），包含 website、version（含 current_build_id / current_version）、packages（含 method/installer_args）、sdk 字段。
- 网页直接下载：游戏详情页购买框新增「下载」按钮（未登录跳登录；免费游戏首次下载自动加入库并累计销量）。`GET /app/<appid>/download` 下载商店当前上架版本的文件包，走 `_send_build`：Flask 1.1.0 / Werkzeug 0.15.6 兼容的 `send_file(attachment_filename=...)`，支持 Range 断点续传（206 / 416）与流式输出大文件；中文文件名同时提供 ASCII 回退名与 RFC 5987 `filename*`，避免旧版 Werkzeug 写响应头时的 latin-1 报错。
- 客户端唤起安装：游戏页「安装」按钮尝试打开 `yqzxhub://install/<appid>`；3 秒内未成功唤起则自动下载客户端（`GET /client/download` 提供 `client/dist/YQZX-client-win7.zip`，同样支持 Range）。客户端启动时在 HKCU 注册 `yqzxhub://` 协议并指向 `start.bat "%1"`；已运行时通过 `client.url` 找到实例并 POST `/api/protocol` 交给运行中的窗口处理，未运行时处理启动参数并在 boot 后安装。`session.acquireAndInstall` 会先调用 `POST /api/client/v1/library/add` 把免费应用加入库（校验上架/未发行），再走标准下载安装流程。网页「网页下载」保留为直接下载文件包的备用入口。
- 客户端解压兼容：`client/lib/content.js` 的 zip 解析支持**数据描述符**（flag bit 3）与 **ZIP64**（EOCD64、中央目录 0x0001 扩展里的 64 位大小/偏移）；当数据描述符导致大小未知时，按 `PK\x07\x08` 定位压缩流。已用 Python 流式 zip、ZIP64+描述符、未知大小描述符等样本验证，解压结果一致；分发包 `client/dist/YQZX-client-win7.zip` 已同步重新打包。
- Windows 7 使用包内自带的 Node.js 16.20.2 与 Electron 22.3.27（Chromium 108），不需要另外安装；Windows 10/11 也兼容。窗口是 Chromium，不再使用 IE/mshta。客户端界面保持 ES5 + XMLHttpRequest。
- 打包：`client\dist\YQZX-client-win7.zip` 已自带 Node.js 16.20.2 和 Electron 22.3.27，解压后双击 `start.bat` 即可；`client\dist\YQZX-client-win7\` 是同一份未压缩目录。zip 用 Python `zipfile` 重新打包，所有条目都不带数据描述符。
- 发布产物：`venv\Scripts\python build_dist.py` 一键输出到根目录 `dist\`：`YQZX-web.zip`（网页部署包：app.py/db.py/data.py/art.py/templates/static/store.db/requirements/NOTES）、`YQZX-client-win7.zip`（客户端构建）、`YQZX.exe`（单文件自解压客户端，116.8 MB）。exe 由 `build\exe-launcher\Launcher.cs` 用 .NET csc 编译（`/target:winexe /platform:x86 /win32icon:icon.ico`，内嵌 `YQZX-flat.zip` 与图标），运行后解压到同目录 `YQZX\`、写 `icon.ico`、再启动 `start.bat`，并记日志 `YQZX-install.log`。客户端窗口与聊天窗口的 `icon` 指向 `client\icon.ico`。
- 图标与 Logo：全站统一用 `static/images/logo.png` 派生的图标资源 —— `icon.ico`（16/24/32/48/64/128/256 多尺寸，用于 favicon 与 exe 图标）、`favicon-32.png`、`logo-48.png`、`logo-96.png`。商店顶栏、页脚、管理控制台（`admin_base.html`）、开发者门户（`partner_base.html`）与客户端顶部栏都显示同一张 logo（`.brand_icon` / `.logo_img` / `.brandicon` 28–34px 圆角）。客户端 `ui\logo-48.png`、`ui\icon.ico` 由 `bin\yqzx.js` 静态路由提供。

---

## YQZXHUB NEXT · 开发者门户增强（yqzxhubwork）

本次在开发者门户基础上做了以下改造，整体采用**黑白简洁风**（深色顶栏 + 白卡片 + 灰底，状态色统一为灰度）：

- **yqzxhubwork 品牌升级**：SDK 页与接口统一升级为 `yqzxhubwork`，新接口前缀 `/api/yqzxhubwork/v1`（auth / install / build / cloud）。旧前缀 `/api/yqzxwork/v1` 全部保留为兼容路由，客户端无需立即改动。函数名、端点名保持 `yqzxwork_*` 不变以免破坏 `url_for`。
- **存档方式优化**：
  - 存档模式可选「本地 + 云（默认，双保险）/ 仅本地 / 仅云」；`sdk_settings.save_mode`、`save_paths`（多路径，每行一个，支持 `%APPDATA%` 等环境变量与通配符）、`save_dir`、`cloud_root`、`cloud_quota` 均可配置。
  - 云存档从「代码强制关闭」改为可开关：开发者可开启/关闭、设云端根目录、配置每玩家配额（1–256MB）。单文件上限 4MB 且不超过配额。客户端 auth 会返回 `cloud` 与 `save_mode`，install 返回 `save_paths`/`save_mode`/`cloud`/`cloud_root`，`settings.json` 的 `sdk` 段同步这些字段。
  - 旧库迁移默认给未配置的存档方式设为 `both`，不覆盖开发者手动关闭的选择。
- **开发者功能补齐**（仿 Steamworks / TapTap 开发者中心）：
  - 数据看板 `/partner/app/<id>/analytics`：拥有玩家、评测、好评率、愿望单、密钥发放、云存档数等真实指标 + 近 30 天新增拥有者/评测趋势图。
  - 评测与反馈 `/partner/app/<id>/reviews`：查看玩家评测并公开回复/删回复；回复显示在商店评测下方。
  - 版本灰度发布：上传时填灰度比例，`builds.rollout_percent`；按玩家稳定哈希放量，未命中回退到上一个全量版本；版本列表显示灰度徽标并可随时调整。
  - 公告运营 `/partner/app/<id>/announcements`：发布/下架/删除公告，已发布公告显示在商店游戏详情页顶部。
- 侧边栏补齐入口：数据看板、评测与反馈、公告运营、yqzxhubwork。

### 依赖说明
原 requirements 固定的是 Flask 1.1 / Werkzeug 0.15（Python 3.7 时代），在 Python 3.11 上用现代版本（Flask 3.x / Werkzeug 3.x / Pillow 12）验证通过；`send_file` 已做 `download_name` / `attachment_filename` 双兼容。

### 默认管理员
`admin / Zly090408@`（登录后可在个人中心修改）。

---

## 追加：商店 UI 美化 + 团队管理 + 卡片间距

- **商店 UI 统一黑灰渐变圆角风**：`store.css` 的 Steam 蓝配色整体替换为黑灰渐变体系（`:root` 变量 + 硬编码颜色映射），主圆角 3px → 12px，按钮统一白灰渐变；顶栏、导航、页脚去掉蓝色残留；`base.html` 的 `page_bg` 内联遮罩改灰度。图片素材（封面/分类色块）保留原色以免页面单调。
- **团队管理页** `/partner/team`（顶栏新增入口）：
  - 开发者认证状态卡：展示个人开发者身份、YQZXOJ ID 与管理员审核状态（已通过/审核中/未通过）。
  - 收到的团队邀请：接受/拒绝。
  - 我的团队：成员列表（已加入/待接受、发起人）、团队状态；拥有者可**邀请已通过管理员认证的个人开发者**加入现有团队（新增 `POST /partner/team/<did>/invite-member`）。
  - 组建规则说明：认证 → 邀请认证成员 → 团队发行。
  - 接受/拒绝邀请后统一跳回团队页。
- **卡片间距统一**：`partner_content` 下直接面板间距统一为 16px（dashboard 原 18px、app_main 16px 不一致的问题已消除）；团队卡片网格用 `auto-fit` 铺满整行。

说明：团队与开发者认证后端逻辑原本已完整（注册填 YQZXOJ ID 待管理员审核、团队须邀请已通过审核的个人开发者、全员接受后生效），本次是集中呈现到独立页面并补充"邀请已认证成员加入现有团队"能力。

---

## 追加：点数商店资源文件夹化（删除占位图）

- **删除占位图**：移除 `_point_item_svg()` 与 `/points/art/<id>.svg` 路由；清空 `point_items` 旧商品目录（信标边框/灯塔表情/迷你资料/贴纸等彩色 SVG 占位图），`data.py` 不再种子化这些商品。保留 `point_items`/`point_inventory` 空表以兼容历史库存。
- **四类资源文件夹**（仿 `bg/bg.json` 机制，位于 `static/images/token/`）：
  - `tx/` 头像、`zybg/` 个人主页背景、`bq/` 表情、`txk/` 头像框
  - 每类含真实图片文件 + `setting.json` 清单（`_comment` + `items[]`：id/file/name/description/price；price=0 免费）。新增资源只需放图片并在 json 加一条。
  - 通用加载函数 `load_token_items(folder)` 按文件 mtime 缓存，禁止路径穿越。
- **商店展示**：点数商店按五类展示（全站背景 bg + 四类新资源），图片为真实文件；`POINT_KINDS` 更新为 avatar/profile_bg/emoticon/frame。
- **兑换与装备**：新增通用 `token_owns(user_id,folder,item_id)` 拥有表 + `users` 的 4 个装备字段（equip_tx/equip_zybg/equip_bq/equip_txk）；新增 `/points/token/<folder>/<id>/redeem|equip`、`/points/token/<folder>/clear` 路由。兑换扣点（price=0 免费）并自动装备。
- **装备生效**：
  - 头像：装备的 tx 图片经 `/avatar/<uid>.svg` 输出（上传自定义头像优先）。
  - 头像框：txk 透明环叠加在头像外圈（装备自定义框时不再叠加身份框）。
  - 个人主页背景：zybg 铺在个人主页 `.sp_header` 顶部，与全站背景独立。
  - 表情：装备后可在个人主页查看；个人主页「精选展示·个性化」提供四类资源切换入口。
  - 首页精选与钱包「已兑换」同步改为新资源数据源。

---

## 追加：点数物品数据库化 + 按游戏/系列分类 + 审核 + 版本管理/商店设置 UI 优化 + 全站黑白风格

- **点数商店物品改为数据库驱动、按游戏/系列分类**：
  - 新增 `shop_items` 表（code/name/description/kind/category/image_url/price/status/submitter_id/review_note），把原 `static/images/token/<folder>/setting.json` + `bg.json` 的资源导入为 `approved` 物品（沿用 tx_1/bg_1 等 code，保证装备/库存兼容）。
  - 商店 `/points/shop` 分类标签改为 distinct `category`（游戏名或系列名，如 pvz / 通用），不再按物品类型分栏；卡片仍显示类型徽标（头像/背景/...）。`?category=` 筛选，旧 `?kind=` 作为兼容过滤保留。
  - 装备逻辑保持不变：兑换/装备后仍写 `users.equip_*` / `background`，token_owns/background_owns 记录拥有；装备后跳回该物品所属分类。
  - 若已有游戏，种子数据为每个游戏补 3 条示例物品（头像/头像框/背景），演示按游戏分类。
- **设置入口**：开发者门户新增「点数物品」`/partner/shop-items`，开发者/管理员可提交物品（名称、游戏/系列分类、类型、点数、图片、描述）。开发者提交 → `pending` 待审核；管理员提交 → `approved` 直接上架。可删除自己未上架的物品。
- **管理员审核**：管理控制台新增「点数商店」`/admin/shop-items`（侧栏带待审角标 `admin_pending_items`），支持按状态筛选、通过/拒绝（带原因反馈）、删除；管理员也可直接添加物品（直接 approved）。图片上传存 `static/images/shop_items/`（PNG/JPG/WEBP/GIF ≤4MB）。
- **版本管理优化**：上传表单增加「更新说明 / 变更日志」（写入 `builds.notes`，列表可查看/行内编辑）；版本列表支持按渠道（正式/测试/内测）与状态（已发布/草稿）筛选；灰度比例增加可视化进度条；布局改为更紧凑的双列网格，统计卡含总数量。
- **商店设置 UI 优化**：`app_store.html` 顶部新增分区锚点导航（上架状态/图标与 Logo/宣传素材/商店展示/标签与分类/发行设置/系统需求），面板加 id 与 sticky 导航，表单控件统一黑灰渐变圆角。
- **全站黑白风格统一**：`store.css` 清除残余 Steam 蓝（个人资料渐变、hover、徽标等改为白/灰），`admin.css` 由蓝色后台主题整体改为与开发者门户一致的黑灰渐变 + 白灰渐变浅色块 + 白色按钮 + 12px 圆角；CSS 版本号升级（store v23 / partner v17 / admin v5）。

### 验证
- 全部页面（商店/点数商店/开发者门户各页/管理后台各页/个人资料/库/社区）返回 200。
- 已验证：管理员直接添加并上架、开发者提交待审、管理员通过/拒绝（原因反馈）、按游戏分类筛选、免费领取与装备、取消装备、版本筛选与灰度编辑。

---

## 追加：开发者商店图片上传区改版（分组 + 示例图，仿 TapTap）

- **每类图片上传改为「当前 / 示例」并排卡片**：`app_store.html` 用 `upload_card` 宏统一渲染，左侧显示当前已上传图片（或占位图），右侧显示示例图（虚线框 + 「示例」标识 + 比例说明），下方为上传/移除按钮。示例图放在 `static/images/examples/`（icon/logo/home/store/library/shot/video 共 7 张 SVG，灰度黑白风格，带尺寸标注）。
- **分组更清晰**：图标/Logo 单独一组（含 Logo 实时预览与滑块）；宣传素材分为「主视觉图」（首页宣传 / 商店首页 / 客户端库三卡并排）、「实机截图」（已上传缩略图 + 示例 + 添加）、「宣传视频」（当前视频 + 示例 + 上传/替换）。每项标题带「必要/可选」标签与尺寸/格式/上限规格说明。
- **样式**：`partner.css` 新增 `.up_grid/.up_card/.up_pair/.up_frame/.up_square/.up_16x9/.up_store` 等，黑灰渐变圆角、示例虚线框、响应式（窄屏自动单列）；CSS 版本 partner v18。
- **后端契约不变**：仍使用 `partner_app_media`（kind=icon/logo/home/store/library/shot/video）、`partner_app_media_delete`、`partner_app_logo`、`partner_app_submit_review`，CSRF 字段保留。
- **验证**：27 个页面全部返回 200；示例图静态资源全部 200；截图确认图标/Logo、主视觉三卡、截图、视频的当前/示例并排布局与黑白风格正常。

---

## 追加：选择即上传 + 进度条 + 表单更改自动保存

- **选择文件即自动上传并显示进度条**：开发者商店页所有图片/视频上传（`upload_card` 宏统一渲染，含图标/Logo/首页宣传/商店首页/客户端库/实机截图/宣传视频）改为 `<label>` 包裹隐藏的 file input，选中文件后用 `XMLHttpRequest.upload.onprogress` 实时显示进度条与百分比，上传成功提示并局部刷新回显；无需再点上传按钮。移除操作仍走原路由。
- **新增后端 JSON 接口**（均带 CSRF 校验，接受 `X-CSRF-Token` 头）：
  - `POST /partner/app/<gid>/media/upload-json`：上传素材，返回 `{ok, kind, mid, filename, url}`。
  - `POST /partner/app/<gid>/media/<mid>/delete-json`：删除素材，返回 `{ok, mid}`。
  - `POST /partner/app/<gid>/autosave`：`_scope=store|logo`，静默保存商店字段或 Logo 设置，返回 `{ok, saved_at}`。
- **表单更改即自动保存**：`store_form` 与 `logo_form` 标注 `js-autosave`，`input/change` 事件 700ms 防抖后 AJAX 保存；右下角状态条显示「准备保存 / 正在保存 / 已自动保存 HH:MM:SS / 保存失败」。`_save_store_fields(quiet=True)`、`_save_logo_fields(quiet=True)` 支持静默保存。
- **原 POST 路由全部保留**：`partner_app_media`、`partner_app_media_delete`、`partner_app_logo`、`partner_app_store` 正常手动提交仍可用，向后兼容。
- **样式**：`partner.css` 新增 `.up_pick/.up_file_pick/.up_progress/.up_upload_msg/.autosave_status`，黑灰渐变圆角风格；CSS 版本 partner v19。
- **验证**：27 个页面全部 200；上传/删除 JSON 接口实测通过；截图确认进度条、「上传成功」与右下角自动保存提示正常显示。

---

## 追加：README + setup 初始化 + 清空商店数据 + 全代码注释

- **README.md**：参照优秀开源项目风格编写，含徽章、简介、核心特性表、界面预览（docs/screenshots/ 6 张截图）、快速开始、目录结构、功能模块、配置说明、技术栈、贡献与 MIT 许可证；新增 `LICENSE`。
- **setup 首次初始化界面**：新增 `/setup` 路由与 `templates/setup.html`（黑灰渐变圆角风格，独立于基础模板）。系统无管理员时，除 `/setup` 与静态资源外所有请求都被引导到初始化页；创建第一个管理员后跳转首页，之后 `/setup` 自动关闭。支持可选环境变量 `SETUP_INVITE` 初始化口令。
- **清空种子数据**：`db.py` 的 `init_db()` 不再调用 `seed_admin`/`seed_catalog`；`data.py` 改为纯说明模块。交付的 `store.db` 为空库（0 用户 / 0 商店物品 / 0 游戏 / 0 开发者），首次运行由用户自行初始化，点数商店由开发者/管理员后续添加。
- **全代码中文注释**：用 AST 精确定位为 app.py（214 条）、db.py、art.py 的全部函数补充 docstring，覆盖 100%（app.py 288/288、db.py 3/3、art.py 5/5），语法与导入校验通过，功能回归全部 200。

---

## 追加：开发者商店上传区改为「一张大图 + 一个大标题」纵向排布

- **需求**：开发者商店设置页（`templates/partner/app_store.html`）的图片上传区原来用多列紧凑网格（`up_grid` 两列、`up_grid_3` 三列），多张图挤在一起；改为每个素材独占一行、一张大图配一个大标题、纵向依次向下排布。
- **样式改动**（`static/css/partner.css`）：
  - `.up_grid / .up_grid_3` 由 grid 多列改为 `flex-direction: column` 单列，块间距 24px；`up_grid_3` 不再三列。
  - `.up_card_title` 字号 14px → 21px、纯白 `#fff`、加粗 700，作为每个区块的大标题。
  - `.up_pair` 当前图/示例图比例由 1:1 改为 1.7:1，当前图更大、示例图作参考；卡片内边距加大到 20px 24px。
  - `.media_sub` 分组标题调整为更淡的灰、加 26px 上边距，层次更清晰。
  - 保留 760px 以下移动端单列适配。
- **缓存版本**：`templates/partner_base.html` 的 partner.css 版本 v19 → v20。
- **验证**：Playwright 截图（图标/Logo/主视觉/截图/视频区块）确认纵向大卡片布局、大标题醒目、黑白灰风格统一；登录访问商店页 200，未登录 302；正式交付库保持空库（0 用户 / 0 游戏）。

---

## 追加：站点设置 / 积分经验体系 / 点数商店分类横排 / 团队共享 / 成就与云存档 / 权限开关

- **站点设置（管理后台 `/admin/settings`）**：新增 `site_settings` 表（key-value）与 5 类设置，管理员可视化配置：
  - **页面布局**：商店首页 10 个板块的显隐与拖动排序（`home_sections`）；`index.html` 每个板块按 `active_home_sections()` 控制渲染。
  - **视觉样式**：强调色 / 页面底色 / 圆角（`theme`），`theme_css()` 生成覆盖 `:root` 变量的 CSS 注入 `base.html`，全站即时生效，颜色值做正则白名单校验防注入。
  - **权限开关**：网页下载、客户端安装包下载、客户端 API、yqzxhubwork API、注册、社区、评测、点数商店、开发者入驻共 9 项（`permissions`）；`before_request` 统一拦截 API 开关（返回 503），各业务路由按开关拦截。`client_download` 等入口也纳入。
  - **积分与经验规则**（`points_rules`）：管理员可配置登录/发评论/社区回复/社区发文/被下载/签到/连签的点数与经验，以及升级经验、每日社区经验上限。
  - **点数商店推荐**（`point_picks` / `shop_featured`）：管理员指定物品 code，控制商店首页「点数精选」与点数商店页顶部「精选推荐」。
- **积分与等级体系重构**：
  - 新增 `users.exp/level/signin_streak/last_signin_date/last_login_date` 字段、`exp_log` 经验流水、`login_rewards` 每日登录去重表。
  - **点数规则**：每日首次登录 +100（登录奖励）、发评论 +50、社区回复 +50、社区发文 +200、应用被下载给开发者 +400（按 下载者+游戏 去重防刷）、签到 +50、连签额外 +100。
  - **经验规则**：与点数对应，另外签到 +50、连签 +100；**评论/社区发文每日经验上限 200**（`community=True` 自动截断）；**200 经验升 1 级**。`level_info()` 统一计算，`_profile_data`、个人主页、钱包页、`_client_profile` 均改用经验等级。
- **点数商店 UI 改版**（`points_shop.html` + `store.css`）：按游戏/系列分组，**每个分类一整排、横向可滑动卡片**（滚轮横向滚动 + 拖拽），排不下用滚动不挤压；顶部「精选推荐」由管理员指定。CSS 版本 store v24。
- **团队应用共享**：新增 `game_shares` 表；应用拥有者可在 `/partner/app/<gid>/share` 把应用共享给其他已认证开发者，对方即可共同管理（商店/版本/成就/yqzxhubwork）。`can_manage_game()` 统一判定拥有或共享，`get_owned_game()` 放行共享者；侧栏新增「应用共享」入口。
- **成就系统**：新增 `achievements`/`user_achievements` 表；开发者在 `/partner/app/<gid>/achievements` 配置成就（编号/名称/图标/奖励点数/经验）；yqzxhubwork 新增 `GET .../achievements`（含解锁状态）与 `POST .../achievements/<code>/unlock`（幂等解锁、发放点数与经验），新旧 API 路径兼容。
- **云存档优化**：新增 `cloud_save_versions` 表；PUT 覆盖前归档旧版本（保留 5 个），新增 `GET .../versions` 版本列表、`POST .../restore` 回滚；下载响应带 MD5 ETag，列表含版本数；DELETE 清理历史。
- **验证**：`test_bigfeature.py` / `test_deep.py` 全部通过（站点设置保存、等级升级、经验上限、登录/签到/连签、成就解锁、云存档版本与回滚、下载奖励与去重、布局显隐、权限开关 503、各页面 200）；Playwright 截图确认点数商店分类横排、站点设置五分区、成就页、钱包页等级经验展示。交付库仍为空库（0 用户 / 0 游戏）。
