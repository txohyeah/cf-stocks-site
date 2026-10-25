# 用户名密码与限流迁移（仅准备，未执行）

本轮没有运行备份、连接 D1、写入 D1 或部署。以下命令留给后续明确授权的维护窗口。

1. 暂停站点访问/用户写入，避免备份多表读取期间或清理期间产生新数据。
2. **先运行** `python3 scripts/backup_d1.py`。必须看到恢复演练及内容 SHA256 校验通过。备份自带源库 DDL，支持旧版 `passphrase_hash` 和新版 `password_hash`；验证失败退出并保留全部旧备份，不得继续删除。
3. 查看 `users` 表结构，确认当前仍为 `passphrase_hash`。执行 `python3 scripts/cf_d1.py exec scripts/migrations/20261025_cleanup_guests.sql`，删除全部游客及其 sessions，只保留 admin。游客由管理员重新创建，不提供存量游客迁移。
4. 执行 `python3 scripts/cf_d1.py exec scripts/migrations/20261025_auth_rate_limit.sql`。它将旧哈希列改名为 `password_hash`，原 admin 哈希不变；创建限流表和索引。该桥接逐条执行，不提供跨语句事务，失败时核对已执行语句后再继续。列改名仅执行一次；新建库直接使用 `schema.sql`，不用执行此迁移。
5. 在另外获得部署授权后发布配套 Worker 与资源。旧 Worker 与新列名不兼容，迁移和切换应安排在同一维护窗口；备份恢复时需配套旧 Worker。确认 admin 能用原用户名与密码登录后，由管理员重新添加游客。

限流是每个 Cloudflare 来源 IP 从首次尝试起一小时 8 次，管理员也受限。先 INSERT OR IGNORE 建行，再执行带条件的单条 UPDATE ... RETURNING 原子预占；只有取得名额才验密。第八次失败和后续请求返回 429、`remaining: 0`、ISO `unlock_at`。成功清零当前 IP 同一窗口计数。限流行在下次该 IP 请求时原位重置；本轮未添加定时清理任务。

登录接口使用 `{username, password}`。游客创建和管理员重置接口保留现有 `{passphrase}` 字段，创建时用户名与初始密码相同；重置和自行改密均不改用户名。自行改密字段仍为 `{current, next}`。

修改范围不含 `web/login.html`、`web/admin.html`、`web/assets/admin.js`，因此由 Worker 在静态响应层生成统一登录表单、更新管理页提示及旧重置提示。通过 Worker 访问时生效；直接打开原静态 HTML 仍是旧表单。顶部各页已有 `/api/me.username` 显示逻辑，无需改动。

`dist` 是 `build.py` 的生成产物。本轮已定向同步 `dist/_worker.js`、三个修改的 JS（article / industries / list），并更新 dist 中 article.html、industries.html、index.html 对应资源的内容指纹；未运行完整构建，未处理 qoq 页面或 seed/update 遗留脚本。

收尾补全：`cf_d1.execute_sql` 新增可选 `params`，保持现有调用兼容；`add_stock.py` 查询、删除、插入全部使用参数绑定，SQL 留档单独转义生成。`--dry-run` 在任何查库前生成本地 SQL 并返回。

本地验证：`node scripts/test_login_rate_limit.mjs` 与 `python3 scripts/test_auth_cleanup.py`（仅抽取纯函数、使用内存模拟和本地 SQLite，不执行备份/导出脚本入口，不连接 D1）。
