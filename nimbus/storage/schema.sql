CREATE EXTENSION IF NOT EXISTS vector;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA IF NOT EXISTS domain;
CREATE SCHEMA IF NOT EXISTS app;
CREATE TABLE IF NOT EXISTS domain.identities(
 user_id text PRIMARY KEY, tenant_id text NOT NULL, role text NOT NULL);
CREATE TABLE IF NOT EXISTS domain.accounts(tenant_id text PRIMARY KEY, body jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS domain.service_statuses(
 service_id text, region text, body jsonb NOT NULL, PRIMARY KEY(service_id, region));
CREATE TABLE IF NOT EXISTS domain.tickets(
 ticket_id text PRIMARY KEY, user_id text NOT NULL, tenant_id text NOT NULL,
 body jsonb NOT NULL, write_key text, UNIQUE (tenant_id,user_id,write_key));
CREATE TABLE IF NOT EXISTS domain.audit(
 request_id text PRIMARY KEY, ticket_id text NOT NULL, replay boolean NOT NULL, logged_at timestamptz DEFAULT now());

CREATE TABLE IF NOT EXISTS app.knowledge_documents(
 document_id text, version integer, scope text NOT NULL, status text NOT NULL,
 title text NOT NULL, source_kind text NOT NULL, body text NOT NULL, PRIMARY KEY(document_id,version));
CREATE TABLE IF NOT EXISTS app.knowledge_chunks(
 chunk_id text PRIMARY KEY, document_id text, version integer, offset_start integer,
 offset_end integer, passage text NOT NULL, model text NOT NULL, embedding vector NOT NULL,
 FOREIGN KEY(document_id,version) REFERENCES app.knowledge_documents ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS app.memory_facts(
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, owner text, name text,
 value text, version integer NOT NULL, deleted boolean DEFAULT false, UNIQUE(owner,name));
CREATE TABLE IF NOT EXISTS app.memory_index(
 id bigint REFERENCES app.memory_facts ON DELETE CASCADE, version integer,
 model text NOT NULL, embedding vector NOT NULL, PRIMARY KEY(id, version));

CREATE TABLE IF NOT EXISTS app.dialogs(
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, owner text, name text, UNIQUE(owner,name));
CREATE TABLE IF NOT EXISTS app.agent_requests(
 request_id text PRIMARY KEY, dialog_id bigint REFERENCES app.dialogs,
 client_key text, fingerprint text NOT NULL, state text NOT NULL DEFAULT 'running',
 started timestamptz DEFAULT now(), ended timestamptz, trace jsonb NOT NULL,
 response jsonb, UNIQUE(dialog_id,client_key));
CREATE TABLE IF NOT EXISTS app.messages(
 seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, dialog_id bigint REFERENCES app.dialogs,
 request_id text UNIQUE REFERENCES app.agent_requests, question text NOT NULL, answer text NOT NULL,
 facts jsonb NOT NULL, corpus text NOT NULL);
CREATE TABLE IF NOT EXISTS app.proposals(
 proposal_id text PRIMARY KEY, dialog_id bigint REFERENCES app.dialogs,
 body jsonb NOT NULL, fingerprint text NOT NULL, state text NOT NULL DEFAULT 'draft',
 ticket_id text);
CREATE TABLE IF NOT EXISTS app.confirmations(
 owner text, client_key text, proposal_id text NOT NULL REFERENCES app.proposals,
 PRIMARY KEY(owner,client_key));
GRANT USAGE ON SCHEMA app TO agent;
GRANT USAGE ON SCHEMA domain TO nimbus_domain;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app TO agent;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA app TO agent;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA domain TO nimbus_domain;
