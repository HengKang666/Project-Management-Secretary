-- T4：todo_task 加 6 列（聊天工作台溯源与执行建议）。幂等，可重复执行。
-- 用法： psql -h 127.0.0.1 -p 5434 -U postgres -d ad_todo -f migrate_todo_task_chat_fields.sql

ALTER TABLE todo_task ADD COLUMN IF NOT EXISTS conversation_id bigint;
ALTER TABLE todo_task ADD COLUMN IF NOT EXISTS message_id bigint;
ALTER TABLE todo_task ADD COLUMN IF NOT EXISTS done_way text;
ALTER TABLE todo_task ADD COLUMN IF NOT EXISTS standard text;
ALTER TABLE todo_task ADD COLUMN IF NOT EXISTS basis text;
ALTER TABLE todo_task ADD COLUMN IF NOT EXISTS advice_json jsonb;

CREATE INDEX IF NOT EXISTS idx_todo_task_conversation ON todo_task (conversation_id);
CREATE INDEX IF NOT EXISTS idx_todo_task_message ON todo_task (message_id);
