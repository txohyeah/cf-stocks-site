-- 先备份！不可逆删除全部非 admin 用户及其会话；保留 admin。
-- 建议维护窗口停止登录/写入，按顺序执行，确认后再启用新 Worker。
DELETE FROM sessions WHERE user_id NOT IN (SELECT id FROM users WHERE role = 'admin');
DELETE FROM users WHERE role != 'admin';
