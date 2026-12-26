-- 旧数据迁移：todo_task.message_id 从「chat_message.seq」改成「chat_message.id」
--
-- 背景：T6/T7 早期版本把 message_id 当 seq 存；W32 起契约要求存 chat_message.id。
-- 旧行读出来会指向错误消息。本脚本把仍指向 seq 的行换成对应消息的 id。
--
-- 判定：同一会话里，若不存在 id = message_id 的消息、但存在 seq = message_id 的消息，
--       说明这一行还是旧语义，换成那条消息的 id。转换后 id 一定存在，再跑一遍不动。
-- 歧义：id 与 seq 恰好相等的行无法区分新旧，脚本不动它们（两种语义指向同一条消息）。
--
-- 跑法： psql -h 127.0.0.1 -p 5434 -U postgres -d ad_todo -f migrate_todo_message_id_seq_to_id.sql
--        （ad_chat schema 在与 ad_todo 同一实例的库里；跨库时先连到 ad_chat 所在库执行或改 schema）

UPDATE todo_task t
SET message_id = m.id
FROM ad_chat.chat_message m
WHERE t.message_id IS NOT NULL
  AND t.conversation_id IS NOT NULL
  AND m.conversation_id = t.conversation_id
  AND m.seq = t.message_id
  AND NOT EXISTS (
      SELECT 1 FROM ad_chat.chat_message x
      WHERE x.id = t.message_id AND x.conversation_id = t.conversation_id
  );

-- 核验（应回 0 行）：仍指向 seq 而不是 id 的行
-- SELECT id, conversation_id, message_id FROM todo_task t
-- WHERE message_id IS NOT NULL AND conversation_id IS NOT NULL
--   AND NOT EXISTS (SELECT 1 FROM ad_chat.chat_message m
--                   WHERE m.id = t.message_id AND m.conversation_id = t.conversation_id);
