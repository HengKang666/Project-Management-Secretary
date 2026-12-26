# -*- coding: utf-8 -*-
"""office schema 幂等建表与最小种子（FND-01 / B01）。

范围（2026-12-22 票面）：
- `office` schema 29 张表：后端设计 §3.3 的 28 张 + `office.config_change`；
  `feedback_event` / `feedback_case` / `correction_candidate` / `eval_case` 取
  《后端设计》§3.3 与《记忆与反馈设计》§3 的字段并集。
- 6 张旧表扩列 + `qa.agent_run.context_version` + `qa.agent_memory.source/source_ref`。
- 最小种子：功能码与 admin/user 默认授予（`office.function_grant`）；不写业务假数据。
- 幂等：全部 `IF NOT EXISTS` / `ON CONFLICT DO NOTHING`；可重复启动；单条失败只记 warning。

调用点：`app/chat/init.py::ensure()` 末尾、`app/main.py` 启动、`app/db_init.py::init_database`。
"""
from __future__ import annotations

import logging

from sqlalchemy import text

from app.core.database import chat_engine
from app.office.constants import DEFAULT_GRANTS, FUNCTION_CODES, USER_FUNCTION_CODES

logger = logging.getLogger(__name__)

EXPECTED_TABLES: tuple[str, ...] = (
    'ds_source',
    'ds_dataset',
    'ds_field',
    'ds_object_map',
    'ds_dataset_rel',
    'data_policy',
    'doc_policy',
    'function_grant',
    'metric_def',
    'metric_version',
    'rule_def',
    'rule_version',
    'intent_rule',
    'tool_def',
    'tool_policy',
    'cfg_release',
    'cfg_active',
    'config_gap',
    'acceptance_question',
    'run_citation',
    'module_run',
    'action_token',
    'action_gate',
    'org_memory',
    'feedback_event',
    'feedback_case',
    'correction_candidate',
    'eval_case',
    'config_change',
    'case_def',
    'case_run',
)

# ── schema + 29 张表 ────────────────────────────────────────────────────
SCHEMA_AND_TABLE_DDL: list[tuple[str, str]] = [
    ('schema office', 'CREATE SCHEMA IF NOT EXISTS office'),
    ('office.ds_source', """
        CREATE TABLE IF NOT EXISTS office.ds_source (
            id              bigserial PRIMARY KEY,
            code            varchar(64) NOT NULL UNIQUE,
            name            text NOT NULL DEFAULT '',
            kind            varchar(16) NOT NULL DEFAULT 'api'
                            CHECK (kind IN ('api','db','file','mq','rpa')),
            config          jsonb NOT NULL DEFAULT '{}'::jsonb,
            credential_ref  varchar(120) NOT NULL DEFAULT '',
            network_zone    text NOT NULL DEFAULT '',
            owner_login     text NOT NULL DEFAULT '',
            enabled         smallint NOT NULL DEFAULT 1,
            status          varchar(16) NOT NULL DEFAULT 'draft'
                            CHECK (status IN ('draft','testing','active','disabled')),
            last_test_at    timestamptz,
            last_test_ok    boolean,
            last_test_msg   text NOT NULL DEFAULT '',
            created_by      text NOT NULL DEFAULT '',
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.ds_dataset', """
        CREATE TABLE IF NOT EXISTS office.ds_dataset (
            id              bigserial PRIMARY KEY,
            source_id       bigint NOT NULL
                            REFERENCES office.ds_source(id) ON DELETE CASCADE,
            code            varchar(64) NOT NULL UNIQUE,
            name            text NOT NULL DEFAULT '',
            kind            varchar(16) NOT NULL DEFAULT 'db_view'
                            CHECK (kind IN ('api','db_view','db_table','file_sheet')),
            locator         jsonb NOT NULL DEFAULT '{}'::jsonb,
            payload_schema  jsonb NOT NULL DEFAULT '{}'::jsonb,
            default_scope   jsonb,
            owner_login     text NOT NULL DEFAULT '',
            enabled         smallint NOT NULL DEFAULT 1,
            status          varchar(16) NOT NULL DEFAULT 'draft'
                            CHECK (status IN ('draft','active','disabled')),
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.ds_field', """
        CREATE TABLE IF NOT EXISTS office.ds_field (
            id                  bigserial PRIMARY KEY,
            dataset_id          bigint NOT NULL
                                REFERENCES office.ds_dataset(id) ON DELETE CASCADE,
            source_name         varchar(128) NOT NULL,
            display_name        text NOT NULL DEFAULT '',
            dtype               varchar(16) NOT NULL DEFAULT '',
            semantic_role       varchar(16) NOT NULL DEFAULT 'text'
                                CHECK (semantic_role IN ('key','dimension','measure','time','text')),
            unit                varchar(32) NOT NULL DEFAULT '',
            nullable            boolean NOT NULL DEFAULT true,
            pk                  boolean NOT NULL DEFAULT false,
            watermark           boolean NOT NULL DEFAULT false,
            mapped_object_type  varchar(32) NOT NULL DEFAULT '',
            mapped_object_field varchar(128) NOT NULL DEFAULT '',
            sensitive_level     varchar(12) NOT NULL DEFAULT 'none'
                                CHECK (sensitive_level IN ('none','internal','sensitive','secret')),
            mask_rule           varchar(32) NOT NULL DEFAULT 'none',
            description         text NOT NULL DEFAULT '',
            sort_no             int NOT NULL DEFAULT 0,
            created_at          timestamptz NOT NULL DEFAULT now(),
            updated_at          timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uk_ds_field_dataset_name UNIQUE (dataset_id, source_name)
        )"""),
    ('office.ds_object_map', """
        CREATE TABLE IF NOT EXISTS office.ds_object_map (
            id                bigserial PRIMARY KEY,
            object_type       varchar(32) NOT NULL,
            source_dataset_id bigint,
            source_field      varchar(128) NOT NULL DEFAULT '',
            source_value      text NOT NULL DEFAULT '',
            canonical_key     text NOT NULL DEFAULT '',
            canonical_name    text NOT NULL DEFAULT '',
            effective_from    timestamptz NOT NULL DEFAULT now(),
            effective_to      timestamptz,
            owner_login       text NOT NULL DEFAULT '',
            note              text NOT NULL DEFAULT '',
            created_at        timestamptz NOT NULL DEFAULT now(),
            updated_at        timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.ds_dataset_rel', """
        CREATE TABLE IF NOT EXISTS office.ds_dataset_rel (
            id                bigserial PRIMARY KEY,
            left_dataset_id   bigint NOT NULL
                              REFERENCES office.ds_dataset(id) ON DELETE CASCADE,
            right_dataset_id  bigint NOT NULL
                              REFERENCES office.ds_dataset(id) ON DELETE CASCADE,
            join_type         varchar(8) NOT NULL DEFAULT 'inner'
                              CHECK (join_type IN ('inner','left')),
            on_expr           jsonb NOT NULL DEFAULT '[]'::jsonb,
            enabled           smallint NOT NULL DEFAULT 1,
            note              text NOT NULL DEFAULT '',
            created_at        timestamptz NOT NULL DEFAULT now(),
            updated_at        timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.data_policy', """
        CREATE TABLE IF NOT EXISTS office.data_policy (
            id             bigserial PRIMARY KEY,
            subject_type   varchar(12) NOT NULL
                           CHECK (subject_type IN ('all','role','user','org')),
            subject_value  varchar(64) NOT NULL DEFAULT '',
            dataset_id     bigint,
            metric_code    varchar(64),
            scope_kind     varchar(16) NOT NULL DEFAULT 'all'
                           CHECK (scope_kind IN ('all','self','dept','dept_tree',
                                                 'org','org_tree','unit','custom')),
            scope_expr     jsonb NOT NULL DEFAULT '[]'::jsonb,
            field_masks    jsonb NOT NULL DEFAULT '{}'::jsonb,
            row_limit      int NOT NULL DEFAULT 2000,
            enabled        smallint NOT NULL DEFAULT 1,
            updated_by     text NOT NULL DEFAULT '',
            created_at     timestamptz NOT NULL DEFAULT now(),
            updated_at     timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.doc_policy', """
        CREATE TABLE IF NOT EXISTS office.doc_policy (
            id              bigserial PRIMARY KEY,
            doc_id          bigint,
            kb_id           bigint,
            subject_type    varchar(12) NOT NULL
                            CHECK (subject_type IN ('role','user','org')),
            subject_value   varchar(64) NOT NULL,
            effect          varchar(8) NOT NULL DEFAULT 'allow'
                            CHECK (effect IN ('allow','deny')),
            sensitive_level varchar(12) NOT NULL DEFAULT 'none',
            enabled         smallint NOT NULL DEFAULT 1,
            updated_by      text NOT NULL DEFAULT '',
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_doc_policy_subject CHECK (doc_id IS NOT NULL OR kb_id IS NOT NULL)
        )"""),
    ('office.function_grant', """
        CREATE TABLE IF NOT EXISTS office.function_grant (
            id             bigserial PRIMARY KEY,
            role_code      varchar(64) NOT NULL,
            function_code  varchar(64) NOT NULL,
            allowed        boolean NOT NULL DEFAULT true,
            updated_by     text NOT NULL DEFAULT '',
            created_at     timestamptz NOT NULL DEFAULT now(),
            updated_at     timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uk_function_grant UNIQUE (role_code, function_code)
        )"""),
    ('office.metric_def', """
        CREATE TABLE IF NOT EXISTS office.metric_def (
            id                  bigserial PRIMARY KEY,
            code                varchar(64) NOT NULL UNIQUE,
            name                varchar(120) NOT NULL DEFAULT '',
            category            text NOT NULL DEFAULT '',
            definition          text NOT NULL DEFAULT '',
            owner_login         text NOT NULL DEFAULT '',
            status              varchar(12) NOT NULL DEFAULT 'draft'
                                CHECK (status IN ('draft','active','retired')),
            current_version_id  bigint,
            created_by          text NOT NULL DEFAULT '',
            created_at          timestamptz NOT NULL DEFAULT now(),
            updated_at          timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.metric_version', """
        CREATE TABLE IF NOT EXISTS office.metric_version (
            id              bigserial PRIMARY KEY,
            metric_id       bigint NOT NULL
                            REFERENCES office.metric_def(id) ON DELETE CASCADE,
            version_no      int NOT NULL DEFAULT 1,
            status          varchar(12) NOT NULL DEFAULT 'draft'
                            CHECK (status IN ('draft','confirmed','published','retired')),
            formula         text NOT NULL,
            source_refs     jsonb NOT NULL DEFAULT '[]'::jsonb,
            dimensions      jsonb NOT NULL DEFAULT '[]'::jsonb,
            filters         jsonb NOT NULL DEFAULT '[]'::jsonb,
            time_field      text NOT NULL DEFAULT '',
            org_field       text NOT NULL DEFAULT '',
            unit            varchar(32) NOT NULL DEFAULT '',
            frequency       varchar(16) NOT NULL DEFAULT '',
            synonyms        jsonb NOT NULL DEFAULT '[]'::jsonb,
            owner_login     text NOT NULL DEFAULT '',
            confirmed_by    text NOT NULL DEFAULT '',
            confirmed_at    timestamptz,
            published_by    text NOT NULL DEFAULT '',
            published_at    timestamptz,
            effective_from  timestamptz,
            change_note     text NOT NULL DEFAULT '',
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uk_metric_version UNIQUE (metric_id, version_no),
            CONSTRAINT ck_metric_version_formula CHECK (btrim(formula) <> '')
        )"""),
    ('office.rule_def', """
        CREATE TABLE IF NOT EXISTS office.rule_def (
            id                  bigserial PRIMARY KEY,
            code                varchar(64) NOT NULL UNIQUE,
            name                varchar(120) NOT NULL DEFAULT '',
            kind                varchar(16) NOT NULL DEFAULT 'prescreen'
                                CHECK (kind IN ('prescreen','alert','quality')),
            scope               jsonb NOT NULL DEFAULT '{}'::jsonb,
            owner_login         text NOT NULL DEFAULT '',
            status              varchar(12) NOT NULL DEFAULT 'draft'
                                CHECK (status IN ('draft','active','retired')),
            current_version_id  bigint,
            created_at          timestamptz NOT NULL DEFAULT now(),
            updated_at          timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.rule_version', """
        CREATE TABLE IF NOT EXISTS office.rule_version (
            id                bigserial PRIMARY KEY,
            rule_id           bigint NOT NULL
                              REFERENCES office.rule_def(id) ON DELETE CASCADE,
            version_no        int NOT NULL DEFAULT 1,
            status            varchar(12) NOT NULL DEFAULT 'draft'
                              CHECK (status IN ('draft','confirmed','published','retired')),
            condition         jsonb NOT NULL DEFAULT '{}'::jsonb,
            threshold         jsonb NOT NULL DEFAULT '{}'::jsonb,
            severity          varchar(8) NOT NULL DEFAULT 'warn'
                              CHECK (severity IN ('info','warn','critical')),
            message_template  text NOT NULL DEFAULT '',
            suggestion        text NOT NULL DEFAULT '',
            basis_doc_id      bigint,
            basis_clause      varchar(120) NOT NULL DEFAULT '',
            trigger           jsonb NOT NULL DEFAULT '{}'::jsonb,
            measure_refs      jsonb NOT NULL DEFAULT '[]'::jsonb,
            owner_login       text NOT NULL DEFAULT '',
            confirmed_by      text NOT NULL DEFAULT '',
            confirmed_at      timestamptz,
            published_by      text NOT NULL DEFAULT '',
            published_at      timestamptz,
            effective_from    timestamptz,
            change_note       text NOT NULL DEFAULT '',
            created_at        timestamptz NOT NULL DEFAULT now(),
            updated_at        timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uk_rule_version UNIQUE (rule_id, version_no)
        )"""),
    ('office.intent_rule', """
        CREATE TABLE IF NOT EXISTS office.intent_rule (
            id              bigserial PRIMARY KEY,
            code            varchar(64) NOT NULL UNIQUE,
            name            varchar(120) NOT NULL DEFAULT '',
            intent_code     varchar(32) NOT NULL,
            module          varchar(24) NOT NULL DEFAULT '',
            examples        jsonb NOT NULL DEFAULT '[]'::jsonb,
            keywords        jsonb NOT NULL DEFAULT '[]'::jsonb,
            required_slots  jsonb NOT NULL DEFAULT '[]'::jsonb,
            slot_spec       jsonb NOT NULL DEFAULT '{}'::jsonb,
            capabilities    jsonb NOT NULL DEFAULT '[]'::jsonb,
            priority        int NOT NULL DEFAULT 100,
            enabled         smallint NOT NULL DEFAULT 1,
            config          jsonb NOT NULL DEFAULT '{}'::jsonb,
            version_no      int NOT NULL DEFAULT 1,
            updated_by      text NOT NULL DEFAULT '',
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.tool_def', """
        CREATE TABLE IF NOT EXISTS office.tool_def (
            id                   bigserial PRIMARY KEY,
            action_id            varchar(96) NOT NULL UNIQUE,
            title                text NOT NULL DEFAULT '',
            system               text NOT NULL DEFAULT '',
            kind                 varchar(8) NOT NULL DEFAULT 'read'
                                 CHECK (kind IN ('read','write')),
            risk                 varchar(4) NOT NULL DEFAULT 'L0'
                                 CHECK (risk IN ('L0','L1','L2','L3')),
            need_confirm         boolean NOT NULL DEFAULT true,
            http                 jsonb NOT NULL DEFAULT '{}'::jsonb,
            params_schema        jsonb NOT NULL DEFAULT '{}'::jsonb,
            response_schema      jsonb NOT NULL DEFAULT '{}'::jsonb,
            timeout_s            numeric(8,2) NOT NULL DEFAULT 10,
            idempotency          text NOT NULL DEFAULT '',
            permission_code      varchar(64) NOT NULL DEFAULT '',
            function_code        varchar(64) NOT NULL DEFAULT '',
            audit_code           varchar(96) NOT NULL DEFAULT '',
            reconcile            jsonb,
            object_type          varchar(32) NOT NULL DEFAULT '',
            object_id_field      varchar(64) NOT NULL DEFAULT '',
            read_tool_code       varchar(64) NOT NULL DEFAULT '',
            read_params          jsonb NOT NULL DEFAULT '{}'::jsonb,
            undo_tool_code       varchar(64) NOT NULL DEFAULT '',
            reversible           boolean NOT NULL DEFAULT false,
            second_confirm_rule  jsonb NOT NULL DEFAULT '{}'::jsonb,
            builtin              boolean NOT NULL DEFAULT false,
            enabled              smallint NOT NULL DEFAULT 1,
            status               varchar(12) NOT NULL DEFAULT 'draft'
                                 CHECK (status IN ('draft','testing','active','disabled')),
            version_no           int NOT NULL DEFAULT 1,
            owner_login          text NOT NULL DEFAULT '',
            created_by           text NOT NULL DEFAULT '',
            created_at           timestamptz NOT NULL DEFAULT now(),
            updated_at           timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.tool_policy', """
        CREATE TABLE IF NOT EXISTS office.tool_policy (
            id                      bigserial PRIMARY KEY,
            tool_id                 bigint NOT NULL
                                    REFERENCES office.tool_def(id) ON DELETE CASCADE,
            subject_type            varchar(12) NOT NULL DEFAULT 'all'
                                    CHECK (subject_type IN ('all','role','user','function')),
            subject_value           varchar(64) NOT NULL DEFAULT '',
            allow                   boolean NOT NULL DEFAULT true,
            max_batch               int NOT NULL DEFAULT 20,
            require_second_confirm  boolean NOT NULL DEFAULT false,
            rate_limit              jsonb NOT NULL DEFAULT '{}'::jsonb,
            effective_from          timestamptz,
            effective_to            timestamptz,
            enabled                 smallint NOT NULL DEFAULT 1,
            updated_by              text NOT NULL DEFAULT '',
            created_at              timestamptz NOT NULL DEFAULT now(),
            updated_at              timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.cfg_release', """
        CREATE TABLE IF NOT EXISTS office.cfg_release (
            id            bigserial PRIMARY KEY,
            batch_id      uuid NOT NULL,
            domain        varchar(24) NOT NULL
                          CHECK (domain IN ('data_access','metrics','rules','routes','tools','permissions')),
            version_no    int NOT NULL,
            snapshot      jsonb NOT NULL DEFAULT '{}'::jsonb,
            checksum      varchar(64) NOT NULL DEFAULT '',
            note          text NOT NULL DEFAULT '',
            created_by    text NOT NULL DEFAULT '',
            published_by  text NOT NULL DEFAULT '',
            published_at  timestamptz NOT NULL DEFAULT now(),
            created_at    timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uk_cfg_release_domain_ver UNIQUE (domain, version_no)
        )"""),
    ('office.cfg_active', """
        CREATE TABLE IF NOT EXISTS office.cfg_active (
            domain      varchar(24) PRIMARY KEY
                        CHECK (domain IN ('data_access','metrics','rules','routes','tools','permissions')),
            release_id  bigint NOT NULL REFERENCES office.cfg_release(id),
            updated_by  text NOT NULL DEFAULT '',
            updated_at  timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.config_gap', """
        CREATE TABLE IF NOT EXISTS office.config_gap (
            id            bigserial PRIMARY KEY,
            run_id        uuid,
            user_id       bigint,
            user_login    text NOT NULL DEFAULT '',
            question      text NOT NULL DEFAULT '',
            missing_kind  varchar(16) NOT NULL DEFAULT 'metric'
                          CHECK (missing_kind IN ('metric','route','dataset','rule','doc','tool','object')),
            missing_ref   varchar(160) NOT NULL DEFAULT '',
            detail        jsonb NOT NULL DEFAULT '{}'::jsonb,
            status        varchar(12) NOT NULL DEFAULT 'open'
                          CHECK (status IN ('open','resolved','ignored')),
            resolved_by   text NOT NULL DEFAULT '',
            resolved_at   timestamptz,
            created_at    timestamptz NOT NULL DEFAULT now(),
            updated_at    timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.acceptance_question', """
        CREATE TABLE IF NOT EXISTS office.acceptance_question (
            id           bigserial PRIMARY KEY,
            scope_type   varchar(12) NOT NULL DEFAULT 'dataset'
                         CHECK (scope_type IN ('dataset','metric','rule','tool')),
            scope_id     bigint,
            question     text NOT NULL,
            expected     jsonb NOT NULL DEFAULT '{}'::jsonb,
            enabled      smallint NOT NULL DEFAULT 1,
            owner_login  text NOT NULL DEFAULT '',
            last_run     jsonb,
            last_run_at  timestamptz,
            created_at   timestamptz NOT NULL DEFAULT now(),
            updated_at   timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.run_citation', """
        CREATE TABLE IF NOT EXISTS office.run_citation (
            id             bigserial PRIMARY KEY,
            run_id         uuid NOT NULL,
            seq            int NOT NULL,
            citation_type  varchar(12) NOT NULL
                           CHECK (citation_type IN ('doc','chunk','metric','dataset','tool','api','rule')),
            ref_id         bigint,
            doc_id         bigint,
            chunk_id       bigint,
            version_no     varchar(40) NOT NULL DEFAULT '',
            title          text NOT NULL DEFAULT '',
            snippet        text NOT NULL DEFAULT '',
            locator        jsonb NOT NULL DEFAULT '{}'::jsonb,
            release_id     bigint,
            created_at     timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uk_run_citation UNIQUE (run_id, seq)
        )"""),
    ('office.module_run', """
        CREATE TABLE IF NOT EXISTS office.module_run (
            id          bigserial PRIMARY KEY,
            run_id      uuid,
            module      varchar(16) NOT NULL
                        CHECK (module IN ('data','analysis','prescreen','alert','writing','action','task','kb','memory','case')),
            input       jsonb NOT NULL DEFAULT '{}'::jsonb,
            output      jsonb NOT NULL DEFAULT '{}'::jsonb,
            status      varchar(12) NOT NULL DEFAULT 'running'
                        CHECK (status IN ('running','done','failed','ask')),
            error       text NOT NULL DEFAULT '',
            elapsed_ms  int NOT NULL DEFAULT 0,
            created_at  timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.action_token', """
        CREATE TABLE IF NOT EXISTS office.action_token (
            id                   bigserial PRIMARY KEY,
            jti                  uuid NOT NULL UNIQUE,
            actor_login          text NOT NULL,
            action_id            varchar(96) NOT NULL,
            draft_id             bigint,
            batch_id             uuid,
            object_type          varchar(32) NOT NULL DEFAULT '',
            object_id            text NOT NULL DEFAULT '',
            params_hash          varchar(64) NOT NULL,
            state_hash           varchar(64) NOT NULL DEFAULT '',
            risk                 varchar(4) NOT NULL DEFAULT 'L0',
            need_second_confirm  boolean NOT NULL DEFAULT false,
            second_confirmed_at  timestamptz,
            expires_at           timestamptz NOT NULL,
            used_at              timestamptz,
            used_by              text NOT NULL DEFAULT '',
            status               varchar(8) NOT NULL DEFAULT 'active'
                                 CHECK (status IN ('active','used','expired','revoked')),
            created_at           timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.action_gate', """
        CREATE TABLE IF NOT EXISTS office.action_gate (
            id             bigserial PRIMARY KEY,
            action_run_id  bigint NOT NULL,
            gate_no        smallint NOT NULL CHECK (gate_no BETWEEN 1 AND 7),
            gate_code      varchar(24) NOT NULL
                           CHECK (gate_code IN ('permission','current_state','rule',
                                                'preview_confirmed','execute','result','audit')),
            status         varchar(8) NOT NULL DEFAULT 'passed'
                           CHECK (status IN ('passed','failed','warned','skipped')),
            detail         jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at     timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uk_action_gate_run_gate UNIQUE (action_run_id, gate_no)
        )"""),
    ('office.org_memory', """
        CREATE TABLE IF NOT EXISTS office.org_memory (
            id                bigserial PRIMARY KEY,
            kind              varchar(16) NOT NULL DEFAULT 'standard'
                              CHECK (kind IN ('standard','preference','fact')),
            text              text NOT NULL DEFAULT '',
            role_codes        jsonb NOT NULL DEFAULT '[]'::jsonb,
            org_scope         jsonb NOT NULL DEFAULT '{}'::jsonb,
            source_memory_id  bigint,
            status            varchar(12) NOT NULL DEFAULT 'pending'
                              CHECK (status IN ('pending','published','retired')),
            version_no        int NOT NULL DEFAULT 1,
            superseded_by     bigint,
            published_by      text NOT NULL DEFAULT '',
            published_at      timestamptz,
            created_by        text NOT NULL DEFAULT '',
            created_at        timestamptz NOT NULL DEFAULT now(),
            updated_at        timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.feedback_event', """
        CREATE TABLE IF NOT EXISTS office.feedback_event (
            id              bigserial PRIMARY KEY,
            created_at      timestamptz NOT NULL DEFAULT now(),
            source          text NOT NULL DEFAULT 'explicit',
            channel         text NOT NULL DEFAULT 'secretary',
            type            varchar(24) NOT NULL DEFAULT '',
            content         text NOT NULL DEFAULT '',
            signal_type     text NOT NULL DEFAULT '',
            target_type     text NOT NULL DEFAULT 'answer',
            target_id       text NOT NULL DEFAULT '',
            run_id          uuid,
            session_id      uuid,
            conversation_id bigint,
            chat_message_id bigint,
            message_id      bigint,
            agent_item_id   bigint,
            user_id         bigint NOT NULL,
            user_login      text NOT NULL DEFAULT '',
            actor_ref       text NOT NULL DEFAULT '',
            role_code       text NOT NULL DEFAULT '',
            query_text      text NOT NULL DEFAULT '',
            query_hash      text NOT NULL DEFAULT '',
            answer_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb,
            payload         jsonb NOT NULL DEFAULT '{}'::jsonb,
            client_token    text NOT NULL DEFAULT '',
            dedupe_key      text NOT NULL DEFAULT '',
            case_id         bigint,
            processed       text NOT NULL DEFAULT 'pending',
            processed_at    timestamptz,
            release_batch_id uuid,
            route_code      varchar(64) NOT NULL DEFAULT '',
            intent_rule_id  bigint,
            metric_refs     jsonb NOT NULL DEFAULT '[]'::jsonb,
            model           varchar(80) NOT NULL DEFAULT '',
            CONSTRAINT ck_feedback_event_source CHECK (source IN ('explicit','implicit')),
            CONSTRAINT ck_feedback_event_channel
                CHECK (channel IN ('secretary','im','module','page','admin')),
            CONSTRAINT ck_feedback_event_type
                CHECK (type = '' OR type IN (
                    'useful','useless','correction','not_found','copy','adopt','edit_draft',
                    'reask','cancel','tool_fail','no_result','correct_answer','correct_metric',
                    'correct_rule','correct_mapping','missing_doc','remember_preference',
                    'page_feedback','draft_edited','rephrase','abandon','tool_failed',
                    'repeat_question')),
            CONSTRAINT ck_feedback_event_signal
                CHECK (signal_type = '' OR signal_type IN (
                    'useful','useless','correct_answer','correct_metric','correct_rule',
                    'correct_mapping','missing_doc','not_found','remember_preference',
                    'page_feedback','draft_edited','reask','rephrase','cancel','abandon',
                    'adopt','copy','tool_failed','no_result','repeat_question')),
            CONSTRAINT ck_feedback_event_processed
                CHECK (processed IN ('pending','linked','case','memory','ignored','aggregated'))
        )"""),
    ('office.feedback_case', """
        CREATE TABLE IF NOT EXISTS office.feedback_case (
            id                bigserial PRIMARY KEY,
            created_at        timestamptz NOT NULL DEFAULT now(),
            updated_at        timestamptz NOT NULL DEFAULT now(),
            event_id          bigint REFERENCES office.feedback_event(id) ON DELETE SET NULL,
            type              varchar(24) NOT NULL DEFAULT '',
            category          text NOT NULL DEFAULT 'unclassified',
            title             text NOT NULL DEFAULT '',
            detail            text NOT NULL DEFAULT '',
            target            text NOT NULL DEFAULT '',
            target_ref        jsonb NOT NULL DEFAULT '{}'::jsonb,
            priority          text NOT NULL DEFAULT 'normal',
            status            text NOT NULL DEFAULT 'new',
            owner_login       text NOT NULL DEFAULT '',
            owner_kind        text NOT NULL DEFAULT '',
            reporter_user_id  bigint,
            reporter_login    text NOT NULL DEFAULT '',
            source_event_ids  bigint[] NOT NULL DEFAULT '{}'::bigint[],
            duplicate_count   integer NOT NULL DEFAULT 0,
            merged_into       bigint,
            repeat_of         bigint,
            dedupe_key        text NOT NULL DEFAULT '',
            sla_hours         integer NOT NULL DEFAULT 24,
            due_at            timestamptz,
            reopen_count      integer NOT NULL DEFAULT 0,
            reject_reason     text NOT NULL DEFAULT '',
            resolution        jsonb NOT NULL DEFAULT '{}'::jsonb,
            resolution_note   text NOT NULL DEFAULT '',
            published_release_id bigint,
            notified_at       timestamptz,
            created_by        text NOT NULL DEFAULT 'system',
            verified_by       text NOT NULL DEFAULT '',
            published_by      text NOT NULL DEFAULT '',
            first_triaged_at  timestamptz,
            assigned_at       timestamptz,
            fixing_at         timestamptz,
            verified_at       timestamptz,
            published_at      timestamptz,
            rejected_at       timestamptz,
            CONSTRAINT ck_feedback_case_category CHECK (category IN (
                'unclassified','personal_preference','experience_standard','fact_correction',
                'metric_correction','rule_correction','mapping_correction','intent_rule_correction',
                'missing_doc','answer_quality','tool_issue','config_gap')),
            CONSTRAINT ck_feedback_case_target
                CHECK (target IN ('','personal_memory','config','doc','eval_ticket')),
            CONSTRAINT ck_feedback_case_status
                CHECK (status IN ('new','triaged','assigned','fixing','verified','published','rejected')),
            CONSTRAINT ck_feedback_case_priority
                CHECK (priority IN ('high','mid','normal','low')),
            CONSTRAINT ck_feedback_case_owner_kind
                CHECK (owner_kind IN ('','metric_owner','rule_owner','doc_owner','platform_admin','reporter')),
            CONSTRAINT ck_feedback_case_merged CHECK (merged_into IS NULL OR merged_into <> id)
        )"""),
    ('office.correction_candidate', """
        CREATE TABLE IF NOT EXISTS office.correction_candidate (
            id                bigserial PRIMARY KEY,
            created_at        timestamptz NOT NULL DEFAULT now(),
            updated_at        timestamptz NOT NULL DEFAULT now(),
            case_id           bigint NOT NULL
                              REFERENCES office.feedback_case(id) ON DELETE CASCADE,
            event_id          bigint,
            kind              varchar(16) NOT NULL DEFAULT '',
            target_type       text NOT NULL DEFAULT '',
            target_id         bigint,
            target_code       text NOT NULL DEFAULT '',
            base_version      text NOT NULL DEFAULT '',
            current_value     jsonb NOT NULL DEFAULT '{}'::jsonb,
            proposed_value    jsonb NOT NULL DEFAULT '{}'::jsonb,
            before_snapshot   jsonb NOT NULL DEFAULT '{}'::jsonb,
            after_snapshot    jsonb NOT NULL DEFAULT '{}'::jsonb,
            diff_hash         text NOT NULL DEFAULT '',
            evidence          jsonb NOT NULL DEFAULT '{}'::jsonb,
            status            text NOT NULL DEFAULT 'draft',
            proposed_by       text NOT NULL DEFAULT '',
            reviewed_by       text NOT NULL DEFAULT '',
            reviewed_at       timestamptz,
            review_note       text NOT NULL DEFAULT '',
            merged_release_id bigint,
            config_change_id  bigint,
            publish_ref       jsonb NOT NULL DEFAULT '{}'::jsonb,
            CONSTRAINT ck_correction_kind
                CHECK (kind = '' OR kind IN ('alias','synonym','formula','threshold',
                                             'mapping','route','doc','prompt')),
            CONSTRAINT ck_correction_target
                CHECK (target_type = '' OR target_type IN (
                    'metric','rule','mapping','synonym','intent_rule','prompt',
                    'retrieval','tool','doc','role_template','config')),
            CONSTRAINT ck_correction_status
                CHECK (status IN ('draft','submitted','reviewing','approved',
                                  'rejected','published','merged','superseded'))
        )"""),
    ('office.eval_case', """
        CREATE TABLE IF NOT EXISTS office.eval_case (
            id                    bigserial PRIMARY KEY,
            created_at            timestamptz NOT NULL DEFAULT now(),
            updated_at            timestamptz NOT NULL DEFAULT now(),
            source_feedback_case_id bigint,
            case_id               bigint,
            event_id              bigint,
            correction_id         bigint,
            category              varchar(16) NOT NULL DEFAULT '',
            cls                   text NOT NULL DEFAULT '反馈',
            question              text NOT NULL,
            expected              jsonb NOT NULL DEFAULT '{}'::jsonb,
            expect                jsonb NOT NULL DEFAULT '{}'::jsonb,
            context               jsonb NOT NULL DEFAULT '{}'::jsonb,
            rubric                text NOT NULL DEFAULT '',
            difficulty            varchar(8) NOT NULL DEFAULT '',
            enabled               boolean NOT NULL DEFAULT true,
            status                text NOT NULL DEFAULT 'new',
            suite_id              bigint,
            last_run_id           bigint,
            last_passed           boolean,
            owner_login           text NOT NULL DEFAULT '',
            note                  text NOT NULL DEFAULT '',
            created_by            text NOT NULL DEFAULT '',
            CONSTRAINT ck_eval_case_status
                CHECK (status IN ('new','approved','in_suite','retired','rejected')),
            CONSTRAINT ck_eval_case_question CHECK (btrim(question) <> '')
        )"""),
    ('office.case_def', """
        CREATE TABLE IF NOT EXISTS office.case_def (
            id           bigserial PRIMARY KEY,
            code         varchar(64) NOT NULL UNIQUE,
            name         text NOT NULL DEFAULT '',
            description  text NOT NULL DEFAULT '',
            system       varchar(64) NOT NULL DEFAULT '',
            enabled      smallint NOT NULL DEFAULT 1,
            trigger      jsonb NOT NULL DEFAULT '{}'::jsonb,
            slots        jsonb NOT NULL DEFAULT '[]'::jsonb,
            identity     jsonb NOT NULL DEFAULT '{}'::jsonb,
            knowledge    jsonb NOT NULL DEFAULT '[]'::jsonb,
            read_spec    jsonb NOT NULL DEFAULT '{}'::jsonb,
            validate     jsonb NOT NULL DEFAULT '[]'::jsonb,
            write_spec   jsonb NOT NULL DEFAULT '{}'::jsonb,
            confirm      jsonb NOT NULL DEFAULT '{}'::jsonb,
            follow_up    jsonb NOT NULL DEFAULT '{}'::jsonb,
            version_no   int NOT NULL DEFAULT 1,
            created_by   text NOT NULL DEFAULT '',
            updated_by   text NOT NULL DEFAULT '',
            created_at   timestamptz NOT NULL DEFAULT now(),
            updated_at   timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.case_run', """
        CREATE TABLE IF NOT EXISTS office.case_run (
            id               bigserial PRIMARY KEY,
            case_def_id      bigint NOT NULL,
            case_code        varchar(64) NOT NULL,
            conversation_id  bigint,
            run_id           uuid,
            user_id          bigint NOT NULL DEFAULT 0,
            actor_login      text NOT NULL DEFAULT '',
            status           varchar(16) NOT NULL DEFAULT 'collecting'
                             CHECK (status IN ('collecting','checking','await_confirm',
                                               'submitted','done','failed','cancelled')),
            slots            jsonb NOT NULL DEFAULT '{}'::jsonb,
            facts            jsonb NOT NULL DEFAULT '{}'::jsonb,
            missing          jsonb NOT NULL DEFAULT '[]'::jsonb,
            steps            jsonb NOT NULL DEFAULT '[]'::jsonb,
            confirm_sheet    jsonb NOT NULL DEFAULT '{}'::jsonb,
            draft_id         bigint,
            receipt          jsonb NOT NULL DEFAULT '{}'::jsonb,
            message_id       bigint,
            error            text NOT NULL DEFAULT '',
            created_at       timestamptz NOT NULL DEFAULT now(),
            updated_at       timestamptz NOT NULL DEFAULT now(),
            closed_at        timestamptz
        )"""),
    ('office.config_change', """
        CREATE TABLE IF NOT EXISTS office.config_change (
            id              bigserial PRIMARY KEY,
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now(),
            change_kind     text NOT NULL,
            target_type     text NOT NULL DEFAULT '',
            target_code     text NOT NULL DEFAULT '',
            from_version    text NOT NULL DEFAULT '',
            to_version      text NOT NULL DEFAULT '',
            diff            jsonb NOT NULL DEFAULT '{}'::jsonb,
            summary         text NOT NULL DEFAULT '',
            reason          text NOT NULL DEFAULT '',
            case_id         bigint,
            correction_id   bigint,
            eval_run_id     bigint,
            eval_result     jsonb NOT NULL DEFAULT '{}'::jsonb,
            status          text NOT NULL DEFAULT 'draft',
            effective       text NOT NULL DEFAULT 'next_request',
            requested_by    text NOT NULL DEFAULT '',
            approved_by     text NOT NULL DEFAULT '',
            published_by    text NOT NULL DEFAULT '',
            approved_at     timestamptz,
            published_at    timestamptz,
            rollback_of     bigint,
            rolled_back_by  bigint,
            CONSTRAINT ck_config_change_kind
                CHECK (change_kind IN ('metric','rule','mapping','synonym','intent_rule',
                                       'prompt','retrieval','tool','doc','role_template','config')),
            CONSTRAINT ck_config_change_status
                CHECK (status IN ('draft','evaluated','approved','published','rolled_back','rejected')),
            CONSTRAINT ck_config_change_effective
                CHECK (effective IN ('next_request','next_deploy'))
        )"""),
]

# ── 新表索引 ─────────────────────────────────────────────────────────────
INDEX_DDL: list[tuple[str, str]] = [
    ('idx_ds_source_kind', 'CREATE INDEX IF NOT EXISTS idx_ds_source_kind ON office.ds_source (kind, enabled)'),
    ('idx_ds_source_owner', 'CREATE INDEX IF NOT EXISTS idx_ds_source_owner ON office.ds_source (owner_login)'),
    ('idx_ds_dataset_source', 'CREATE INDEX IF NOT EXISTS idx_ds_dataset_source ON office.ds_dataset (source_id)'),
    ('idx_ds_field_dataset', 'CREATE INDEX IF NOT EXISTS idx_ds_field_dataset ON office.ds_field (dataset_id, sort_no)'),
    ('uk_ds_object_map_active', """
        CREATE UNIQUE INDEX IF NOT EXISTS uk_ds_object_map_active
            ON office.ds_object_map (object_type, COALESCE(source_dataset_id, 0),
                                     source_field, source_value)
            WHERE effective_to IS NULL"""),
    ('idx_ds_object_map_canonical', 'CREATE INDEX IF NOT EXISTS idx_ds_object_map_canonical ON office.ds_object_map (object_type, canonical_key)'),
    ('idx_ds_dataset_rel', 'CREATE INDEX IF NOT EXISTS idx_ds_dataset_rel ON office.ds_dataset_rel (left_dataset_id, right_dataset_id)'),
    ('idx_data_policy_dataset', 'CREATE INDEX IF NOT EXISTS idx_data_policy_dataset ON office.data_policy (dataset_id, enabled)'),
    ('idx_data_policy_subject', 'CREATE INDEX IF NOT EXISTS idx_data_policy_subject ON office.data_policy (subject_type, subject_value)'),
    ('idx_doc_policy', 'CREATE INDEX IF NOT EXISTS idx_doc_policy ON office.doc_policy (doc_id, subject_type, subject_value)'),
    ('idx_doc_policy_kb', 'CREATE INDEX IF NOT EXISTS idx_doc_policy_kb ON office.doc_policy (kb_id)'),
    ('idx_metric_def_status', 'CREATE INDEX IF NOT EXISTS idx_metric_def_status ON office.metric_def (status)'),
    ('idx_metric_version_status', 'CREATE INDEX IF NOT EXISTS idx_metric_version_status ON office.metric_version (metric_id, status)'),
    ('idx_rule_def_kind', 'CREATE INDEX IF NOT EXISTS idx_rule_def_kind ON office.rule_def (kind, status)'),
    ('idx_rule_version_status', 'CREATE INDEX IF NOT EXISTS idx_rule_version_status ON office.rule_version (rule_id, status)'),
    ('idx_intent_rule_enabled', 'CREATE INDEX IF NOT EXISTS idx_intent_rule_enabled ON office.intent_rule (enabled, priority DESC)'),
    ('idx_tool_def_kind', 'CREATE INDEX IF NOT EXISTS idx_tool_def_kind ON office.tool_def (kind, enabled, status)'),
    ('idx_tool_def_function', 'CREATE INDEX IF NOT EXISTS idx_tool_def_function ON office.tool_def (function_code)'),
    ('uk_tool_policy_subject', """
        CREATE UNIQUE INDEX IF NOT EXISTS uk_tool_policy_subject
            ON office.tool_policy (tool_id, subject_type, subject_value)
            WHERE effective_to IS NULL"""),
    ('idx_cfg_release_batch', 'CREATE INDEX IF NOT EXISTS idx_cfg_release_batch ON office.cfg_release (batch_id)'),
    ('idx_cfg_release_domain', 'CREATE INDEX IF NOT EXISTS idx_cfg_release_domain ON office.cfg_release (domain, id DESC)'),
    ('idx_config_gap_status', 'CREATE INDEX IF NOT EXISTS idx_config_gap_status ON office.config_gap (status, created_at DESC)'),
    ('idx_config_gap_ref', 'CREATE INDEX IF NOT EXISTS idx_config_gap_ref ON office.config_gap (missing_ref)'),
    ('idx_acceptance_scope', 'CREATE INDEX IF NOT EXISTS idx_acceptance_scope ON office.acceptance_question (scope_type, scope_id)'),
    ('idx_run_citation_type', 'CREATE INDEX IF NOT EXISTS idx_run_citation_type ON office.run_citation (citation_type, ref_id)'),
    ('idx_module_run_id', 'CREATE INDEX IF NOT EXISTS idx_module_run_id ON office.module_run (run_id)'),
    ('idx_module_run_module', 'CREATE INDEX IF NOT EXISTS idx_module_run_module ON office.module_run (module, created_at DESC)'),
    ('idx_action_token_actor', 'CREATE INDEX IF NOT EXISTS idx_action_token_actor ON office.action_token (actor_login, action_id, created_at DESC)'),
    ('idx_action_token_expires', "CREATE INDEX IF NOT EXISTS idx_action_token_expires ON office.action_token (expires_at) WHERE status = 'active'"),
    ('idx_action_token_draft', 'CREATE INDEX IF NOT EXISTS idx_action_token_draft ON office.action_token (draft_id)'),
    ('idx_org_memory_status', 'CREATE INDEX IF NOT EXISTS idx_org_memory_status ON office.org_memory (status, kind)'),
    ('idx_org_memory_source', 'CREATE INDEX IF NOT EXISTS idx_org_memory_source ON office.org_memory (source_memory_id)'),
    ('uk_feedback_event_token', "CREATE UNIQUE INDEX IF NOT EXISTS uk_feedback_event_token ON office.feedback_event (client_token) WHERE client_token <> ''"),
    ('idx_feedback_event_time', 'CREATE INDEX IF NOT EXISTS idx_feedback_event_time ON office.feedback_event (created_at DESC)'),
    ('idx_feedback_event_signal', 'CREATE INDEX IF NOT EXISTS idx_feedback_event_signal ON office.feedback_event (signal_type, created_at DESC)'),
    ('idx_feedback_event_user', 'CREATE INDEX IF NOT EXISTS idx_feedback_event_user ON office.feedback_event (user_id, created_at DESC)'),
    ('idx_feedback_event_run', 'CREATE INDEX IF NOT EXISTS idx_feedback_event_run ON office.feedback_event (run_id)'),
    ('idx_feedback_event_case', 'CREATE INDEX IF NOT EXISTS idx_feedback_event_case ON office.feedback_event (case_id)'),
    ('idx_feedback_event_type', 'CREATE INDEX IF NOT EXISTS idx_feedback_event_type ON office.feedback_event (type, created_at DESC)'),
    ('uk_feedback_case_dedupe', """
        CREATE UNIQUE INDEX IF NOT EXISTS uk_feedback_case_dedupe
            ON office.feedback_case (dedupe_key)
            WHERE dedupe_key <> '' AND status NOT IN ('rejected','published')"""),
    ('idx_feedback_case_queue', 'CREATE INDEX IF NOT EXISTS idx_feedback_case_queue ON office.feedback_case (status, priority, due_at)'),
    ('idx_feedback_case_owner', 'CREATE INDEX IF NOT EXISTS idx_feedback_case_owner ON office.feedback_case (owner_login, status)'),
    ('idx_feedback_case_reporter', 'CREATE INDEX IF NOT EXISTS idx_feedback_case_reporter ON office.feedback_case (reporter_user_id, created_at DESC)'),
    ('idx_feedback_case_target', 'CREATE INDEX IF NOT EXISTS idx_feedback_case_target ON office.feedback_case (target, category)'),
    ('idx_correction_case', 'CREATE INDEX IF NOT EXISTS idx_correction_case ON office.correction_candidate (case_id)'),
    ('idx_correction_target', 'CREATE INDEX IF NOT EXISTS idx_correction_target ON office.correction_candidate (target_type, target_code)'),
    ('idx_correction_status', 'CREATE INDEX IF NOT EXISTS idx_correction_status ON office.correction_candidate (status)'),
    ('idx_eval_case_status', 'CREATE INDEX IF NOT EXISTS idx_eval_case_status ON office.eval_case (status)'),
    ('idx_eval_case_case', 'CREATE INDEX IF NOT EXISTS idx_eval_case_case ON office.eval_case (case_id)'),
    ('idx_eval_case_category', 'CREATE INDEX IF NOT EXISTS idx_eval_case_category ON office.eval_case (category, enabled)'),
    ('idx_config_change_target', 'CREATE INDEX IF NOT EXISTS idx_config_change_target ON office.config_change (target_type, target_code, published_at DESC)'),
    ('idx_config_change_status', 'CREATE INDEX IF NOT EXISTS idx_config_change_status ON office.config_change (status)'),
    ('idx_config_change_case', 'CREATE INDEX IF NOT EXISTS idx_config_change_case ON office.config_change (case_id)'),
    ('idx_case_def_enabled', 'CREATE INDEX IF NOT EXISTS idx_case_def_enabled ON office.case_def (enabled)'),
    ('idx_case_run_conv', 'CREATE INDEX IF NOT EXISTS idx_case_run_conv ON office.case_run (conversation_id, actor_login, status)'),
    ('idx_case_run_actor', 'CREATE INDEX IF NOT EXISTS idx_case_run_actor ON office.case_run (actor_login, created_at DESC)'),
    ('idx_case_run_draft', 'CREATE INDEX IF NOT EXISTS idx_case_run_draft ON office.case_run (draft_id) WHERE draft_id IS NOT NULL'),
]

# ── 旧表扩列（6 张 + qa.agent_run.context_version + qa.agent_memory.source/source_ref）──
OLD_TABLE_DDL: list[tuple[str, str]] = [
    ('qa.agent_run 扩列', """
        ALTER TABLE IF EXISTS qa.agent_run
            ADD COLUMN IF NOT EXISTS conversation_id bigint,
            ADD COLUMN IF NOT EXISTS chat_message_id bigint,
            ADD COLUMN IF NOT EXISTS intent_code varchar(32),
            ADD COLUMN IF NOT EXISTS intent_rule_id bigint,
            ADD COLUMN IF NOT EXISTS confidence numeric(4,3),
            ADD COLUMN IF NOT EXISTS route_trace jsonb,
            ADD COLUMN IF NOT EXISTS release_batch_id uuid,
            ADD COLUMN IF NOT EXISTS answer_snapshot jsonb,
            ADD COLUMN IF NOT EXISTS finished_at timestamptz,
            ADD COLUMN IF NOT EXISTS context_version jsonb"""),
    ('qa.agent_span 扩列', """
        ALTER TABLE IF EXISTS qa.agent_span
            ADD COLUMN IF NOT EXISTS tool_def_id bigint,
            ADD COLUMN IF NOT EXISTS action_run_id bigint"""),
    ('qa.eval_item 扩列', """
        ALTER TABLE IF EXISTS qa.eval_item
            ADD COLUMN IF NOT EXISTS case_id bigint"""),
    ('ad_chat.chat_action_draft 扩列', """
        ALTER TABLE IF EXISTS ad_chat.chat_action_draft
            ADD COLUMN IF NOT EXISTS run_id uuid,
            ADD COLUMN IF NOT EXISTS object_type varchar(32),
            ADD COLUMN IF NOT EXISTS object_id text,
            ADD COLUMN IF NOT EXISTS state_hash varchar(64),
            ADD COLUMN IF NOT EXISTS risk_level varchar(4),
            ADD COLUMN IF NOT EXISTS need_second_confirm boolean DEFAULT false,
            ADD COLUMN IF NOT EXISTS second_confirmed_at timestamptz,
            ADD COLUMN IF NOT EXISTS undo_tool varchar(96)"""),
    ('ad_chat.action_run 扩列', """
        ALTER TABLE IF EXISTS ad_chat.action_run
            ADD COLUMN IF NOT EXISTS draft_id bigint,
            ADD COLUMN IF NOT EXISTS run_id uuid,
            ADD COLUMN IF NOT EXISTS token_id bigint,
            ADD COLUMN IF NOT EXISTS object_type varchar(32),
            ADD COLUMN IF NOT EXISTS object_id text,
            ADD COLUMN IF NOT EXISTS before_snapshot jsonb,
            ADD COLUMN IF NOT EXISTS after_snapshot jsonb,
            ADD COLUMN IF NOT EXISTS batch_id uuid"""),
    ('ad_chat.chat_task 扩列', """
        ALTER TABLE IF EXISTS ad_chat.chat_task
            ADD COLUMN IF NOT EXISTS source_run_id uuid"""),
    ('qa.agent_memory 扩列', """
        ALTER TABLE IF EXISTS qa.agent_memory
            ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT '',
            ADD COLUMN IF NOT EXISTS source_ref text NOT NULL DEFAULT ''"""),
    # CORE-02：doc_policy 启停开关（FND-01 建表时没有，老库补列；新库在 CREATE TABLE 里已有）
    ('office.doc_policy 补 enabled', """
        ALTER TABLE IF EXISTS office.doc_policy
            ADD COLUMN IF NOT EXISTS enabled smallint NOT NULL DEFAULT 1"""),
    # ACT-01：改前回读工具的参数映射（如 workorder.get 的 {id:id}；预算 context 的 {countyCompanyId,year}）
    ('office.tool_def 补 read_params', """
        ALTER TABLE IF EXISTS office.tool_def
            ADD COLUMN IF NOT EXISTS read_params jsonb NOT NULL DEFAULT '{}'::jsonb"""),
    # ACT-01：'preview_confirmed' 长 17，FND-01 建表时 varchar(16) 装不下，放宽到 24
    ('office.action_gate 放宽 gate_code', """
        ALTER TABLE IF EXISTS office.action_gate
            ALTER COLUMN gate_code TYPE varchar(24)"""),
    # QA-FIX-05：module_run.module 允许 'memory'（自然语言记忆模块）；已包含则跳过
    ('office.module_run 允许 memory', """
        DO $$ BEGIN
          IF to_regclass('office.module_run') IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'office.module_run'::regclass
              AND conname = 'module_run_module_check'
              AND pg_get_constraintdef(oid) LIKE '%memory%'
              AND pg_get_constraintdef(oid) LIKE '%case%'
          ) THEN
            ALTER TABLE office.module_run DROP CONSTRAINT IF EXISTS module_run_module_check;
            ALTER TABLE office.module_run ADD CONSTRAINT module_run_module_check
              CHECK (module IN ('data','analysis','prescreen','alert','writing','action',
                                'task','kb','memory','case'));
          END IF;
        END $$"""),
]

# 旧表新增列上的查询索引（表可能尚未建：to_regclass 守卫）
OLD_INDEX_DDL: list[tuple[str, str]] = [
    ('idx_agent_run_conversation', """
        DO $$ BEGIN
          IF to_regclass('qa.agent_run') IS NOT NULL THEN
            EXECUTE 'CREATE INDEX IF NOT EXISTS idx_agent_run_conversation
                     ON qa.agent_run (conversation_id) WHERE conversation_id IS NOT NULL';
          END IF;
        END $$"""),
    ('idx_agent_run_release', """
        DO $$ BEGIN
          IF to_regclass('qa.agent_run') IS NOT NULL THEN
            EXECUTE 'CREATE INDEX IF NOT EXISTS idx_agent_run_release
                     ON qa.agent_run (release_batch_id) WHERE release_batch_id IS NOT NULL';
          END IF;
        END $$"""),
    ('idx_eval_item_case', """
        DO $$ BEGIN
          IF to_regclass('qa.eval_item') IS NOT NULL THEN
            EXECUTE 'CREATE INDEX IF NOT EXISTS idx_eval_item_case ON qa.eval_item (case_id)';
          END IF;
        END $$"""),
    ('idx_chat_action_draft_run', """
        DO $$ BEGIN
          IF to_regclass('ad_chat.chat_action_draft') IS NOT NULL THEN
            EXECUTE 'CREATE INDEX IF NOT EXISTS idx_chat_action_draft_run
                     ON ad_chat.chat_action_draft (run_id) WHERE run_id IS NOT NULL';
          END IF;
        END $$"""),
    ('idx_action_run_draft', """
        DO $$ BEGIN
          IF to_regclass('ad_chat.action_run') IS NOT NULL THEN
            EXECUTE 'CREATE INDEX IF NOT EXISTS idx_action_run_draft ON ad_chat.action_run (draft_id)';
          END IF;
        END $$"""),
    ('idx_chat_task_source_run', """
        DO $$ BEGIN
          IF to_regclass('ad_chat.chat_task') IS NOT NULL THEN
            EXECUTE 'CREATE INDEX IF NOT EXISTS idx_chat_task_source_run
                     ON ad_chat.chat_task (source_run_id) WHERE source_run_id IS NOT NULL';
          END IF;
        END $$"""),
]


def _ensure_legacy_tables() -> None:
    """确保 6 张旧表里由 actions 懒建的几张先存在（幂等）；失败不挡。"""
    for modname in ('app.actions.store', 'app.actions.drafts', 'app.actions.orchestration'):
        try:
            mod = __import__(modname, fromlist=['ensure_schema'])
            mod.ensure_schema()
        except Exception as exc:                        # noqa: BLE001 - 旧表建不了不挡 office 建表
            logger.warning('office_init_legacy_tables_failed %s: %s', modname, exc)


def _run(conn, statements: list[tuple[str, str]]) -> tuple[int, list[str]]:
    applied = 0
    failed: list[str] = []
    for label, sql in statements:
        try:
            conn.execute(text(sql))
            conn.commit()
            applied += 1
        except Exception as exc:                        # noqa: BLE001 - 单条失败记录后继续
            conn.rollback()
            failed.append(label)
            logger.warning('office init 「%s」失败：%s', label, exc)
    return applied, failed


def _seed(conn) -> tuple[int, list[str]]:
    """最小种子：功能码默认授予（admin 全量 / user 基础模块）；幂等。"""
    inserted = 0
    failed: list[str] = []
    for role, code in DEFAULT_GRANTS:
        try:
            res = conn.execute(text(
                'INSERT INTO office.function_grant (role_code, function_code, allowed, updated_by) '
                "VALUES (:r, :c, true, 'seed') "
                'ON CONFLICT (role_code, function_code) DO NOTHING'
            ), {'r': role, 'c': code})
            conn.commit()
            inserted += int(res.rowcount or 0)
        except Exception as exc:                        # noqa: BLE001
            conn.rollback()
            failed.append('seed:%s:%s' % (role, code))
            logger.warning('office seed grant %s/%s 失败：%s', role, code, exc)
    return inserted, failed


def ensure() -> dict:
    """建 office 全部表/索引/旧表扩列并写种子；幂等可重复执行。"""
    _ensure_legacy_tables()
    applied = 0
    failed: list[str] = []
    seeded = 0
    try:
        with chat_engine.connect() as conn:
            n, f = _run(conn, SCHEMA_AND_TABLE_DDL + INDEX_DDL + OLD_TABLE_DDL + OLD_INDEX_DDL)
            applied += n
            failed += f
            seeded, sf = _seed(conn)
            failed += sf
    except Exception as exc:                            # noqa: BLE001 - 连库失败不挡旧功能
        logger.warning('office init 连接/执行失败：%s', exc)
        return {'ok': False, 'applied': applied, 'seeded': seeded,
                'failed': failed + ['fatal:%s' % type(exc).__name__],
                'error': str(exc)[:300]}
    # CASE-01：内置事项定义最小种子（幂等，不覆盖管理员改过的）
    case_seeded = 0
    try:
        from app.office import cases as office_cases

        case_seeded = office_cases.ensure_defaults()
    except Exception as exc:                            # noqa: BLE001 - 事项种子失败不挡旧功能
        failed.append('seed:case_def')
        logger.warning('office case_def seed failed: %s', exc)
    out = {'ok': not failed, 'applied': applied, 'seeded': seeded,
           'case_seeded': case_seeded, 'failed': failed}
    if failed:
        logger.warning('office init 有 %d 项失败：%s', len(failed), failed[:10])
    return out


def health() -> dict:
    """`/health` 用：office 是否就绪（表齐全、功能码种子可用）。"""
    try:
        with chat_engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'office'")).scalars().all()
            tables = sorted(set(str(r) for r in rows))
            grants = None
            if 'function_grant' in tables:
                try:
                    grants = int(conn.execute(text(
                        'SELECT count(*) FROM office.function_grant')).scalar() or 0)
                except Exception:                       # noqa: BLE001
                    grants = None
        missing = [t for t in EXPECTED_TABLES if t not in tables]
        return {
            'ok': not missing,
            'schema': 'office',
            'tables': len(tables),
            'expected': len(EXPECTED_TABLES),
            'missing': missing,
            'function_grants': grants,
        }
    except Exception as exc:                            # noqa: BLE001
        return {
            'ok': False,
            'schema': 'office',
            'tables': 0,
            'expected': len(EXPECTED_TABLES),
            'missing': list(EXPECTED_TABLES),
            'error': '%s: %s' % (type(exc).__name__, str(exc)[:200]),
        }


def function_code_catalog() -> dict:
    """只读清单（供管理/测试对照）：功能码集与默认授予。"""
    return {
        'codes': list(FUNCTION_CODES),
        'user_codes': list(USER_FUNCTION_CODES),
        'default_grants': [{'role_code': r, 'function_code': c} for r, c in DEFAULT_GRANTS],
    }
