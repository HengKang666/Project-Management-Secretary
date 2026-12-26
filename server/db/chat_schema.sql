-- 聊天工作台 T1：ad_chat schema 的两张表（与 app/chat/init.py 的幂等建表一致）
-- 用法： psql -h 127.0.0.1 -p 5434 -U postgres -d ad_new -f chat_schema.sql

CREATE SCHEMA IF NOT EXISTS ad_chat;

CREATE TABLE IF NOT EXISTS ad_chat.chat_conversation (
    id               bigserial PRIMARY KEY,
    kind             text        NOT NULL DEFAULT 'group',
    name             text        NOT NULL DEFAULT '',
    creator_login    text        NOT NULL,
    agent_session_id bigint,
    last_seq         bigint      NOT NULL DEFAULT 0,
    created_at       timestamptz NOT NULL DEFAULT now(),
    deleted_flag     smallint    NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_chat_conv_kind ON ad_chat.chat_conversation (kind, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_chat_conv_creator ON ad_chat.chat_conversation (creator_login);

CREATE TABLE IF NOT EXISTS ad_chat.chat_member (
    conversation_id bigint      NOT NULL,
    login           text        NOT NULL,
    name            text        NOT NULL DEFAULT '',
    role            text        NOT NULL DEFAULT 'member',
    joined_at       timestamptz NOT NULL DEFAULT now(),
    last_read_seq   bigint      NOT NULL DEFAULT 0,
    deleted_flag    smallint    NOT NULL DEFAULT 0,
    PRIMARY KEY (conversation_id, login)
);
CREATE INDEX IF NOT EXISTS idx_chat_member_login ON ad_chat.chat_member (login, deleted_flag);

-- T2：消息表（seq 在每个会话内连续；已读用 chat_member.last_read_seq）
CREATE TABLE IF NOT EXISTS ad_chat.chat_message (
    id              bigserial PRIMARY KEY,
    conversation_id bigint      NOT NULL,
    seq             bigint      NOT NULL,
    sender_login    text        NOT NULL,
    sender_kind     text        NOT NULL DEFAULT 'human',
    kind            text        NOT NULL DEFAULT 'text',
    body            jsonb       NOT NULL DEFAULT '{}'::jsonb,
    reply_to_id     bigint,
    card_json       jsonb,
    created_at      timestamptz NOT NULL DEFAULT now(),
    deleted_flag    smallint    NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS uk_chat_message_seq ON ad_chat.chat_message (conversation_id, seq);
CREATE INDEX IF NOT EXISTS idx_chat_message_conv ON ad_chat.chat_message (conversation_id, seq DESC);

-- T5/T6：任务识别草稿（确认一条只建一个任务）
CREATE TABLE IF NOT EXISTS ad_chat.chat_task_draft (
    id              bigserial PRIMARY KEY,
    message_id      bigint      NOT NULL,
    conversation_id bigint      NOT NULL,
    payload         jsonb       NOT NULL DEFAULT '{}'::jsonb,
    status          text        NOT NULL DEFAULT 'pending',
    task_id         bigint,
    created_by      text        NOT NULL DEFAULT '',
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_chat_draft_conv ON ad_chat.chat_task_draft (conversation_id, status);

-- 已有库补外键（CREATE TABLE IF NOT EXISTS 在旧表上是空操作，这里显式补，幂等）
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_chat_member_conv') THEN
    ALTER TABLE ad_chat.chat_member ADD CONSTRAINT fk_chat_member_conv
      FOREIGN KEY (conversation_id) REFERENCES ad_chat.chat_conversation (id) ON DELETE CASCADE;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_chat_message_conv') THEN
    ALTER TABLE ad_chat.chat_message ADD CONSTRAINT fk_chat_message_conv
      FOREIGN KEY (conversation_id) REFERENCES ad_chat.chat_conversation (id) ON DELETE CASCADE;
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_chat_draft_conv') THEN
    ALTER TABLE ad_chat.chat_task_draft ADD CONSTRAINT fk_chat_draft_conv
      FOREIGN KEY (conversation_id) REFERENCES ad_chat.chat_conversation (id) ON DELETE CASCADE;
  END IF;
END $$;