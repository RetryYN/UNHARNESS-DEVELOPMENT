-- A ticket is immutable. Only the latest issuance for the operation may commit.
CREATE TABLE IF NOT EXISTS tickets(
  serial INTEGER PRIMARY KEY AUTOINCREMENT, operation TEXT NOT NULL, generation INTEGER NOT NULL,
  target TEXT NOT NULL, worker TEXT NOT NULL, expires INTEGER NOT NULL, board_version INTEGER NOT NULL, policy TEXT NOT NULL,
  UNIQUE(operation,generation));
CREATE TABLE IF NOT EXISTS authority(id TEXT PRIMARY KEY, version INTEGER NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS receipts(operation TEXT PRIMARY KEY, binding TEXT, id TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS recovery_ids(
  operation TEXT PRIMARY KEY, fact INTEGER UNIQUE NOT NULL, execution_id TEXT UNIQUE NOT NULL);

CREATE VIEW IF NOT EXISTS eligible AS
SELECT t.*, CAST(unixepoch('subsec')*1000 AS INTEGER) AS tick
FROM tickets t
JOIN board b ON b.version>=t.board_version
JOIN json_each(b.snapshot,'$[1]') grant_row ON grant_row.key=t.operation AND grant_row.value=t.policy
JOIN leases l ON l.task=t.operation AND l.generation=t.generation
JOIN assignments a ON a.operation=t.operation AND a.generation=t.generation
JOIN authority x ON x.id=t.operation
WHERE t.serial=x.version AND t.serial=a.revision AND a.rejected=0 AND a.gate='ready'
  AND t.serial=(SELECT max(serial) FROM tickets WHERE operation=t.operation)
  AND a.generation=(SELECT max(generation) FROM assignments WHERE operation=t.operation)
  AND l.worker=t.worker AND a.worker=t.worker AND l.target=t.target AND a.target=t.target
  AND l.state='pending' AND l.expires=t.expires AND a.expires=t.expires
  AND json_extract(l.paths,'$[0]')=t.operation AND json_array_length(l.paths)=1
  AND json_extract(x.body,'$.input.current.requestId')=t.operation
  AND json_extract(x.body,'$.input.current.repositories[0].head')=t.target
  AND json_extract(x.body,'$.input.run.workerId')=t.worker
  AND json_extract(x.body,'$.grant.operation')=t.operation
  AND json_extract(x.body,'$.grant.actor')=t.worker
  AND json_extract(x.body,'$.grant.generation')=t.generation
  AND json_extract(x.body,'$.grant.expires')=t.expires
  AND json_extract(x.body,'$.grant.revoked')=0
  AND NOT EXISTS (SELECT 1 FROM facts WHERE operation=t.operation AND generation=t.generation)
  AND NOT EXISTS (SELECT 1 FROM writes WHERE task=t.operation);

-- Runs inside receive's BEGIN IMMEDIATE, including the issuer recheck.
CREATE TRIGGER IF NOT EXISTS confirm_receipt AFTER INSERT ON receipts BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM eligible WHERE operation=NEW.operation AND tick<expires
      AND tick >= (SELECT tick FROM observed)
  ) THEN RAISE(ABORT,'delegation changed') END;
  INSERT INTO writes(task,generation,path,value)
    SELECT operation,generation,operation,'dispatch' FROM eligible WHERE operation=NEW.operation;
  INSERT INTO facts(operation,generation,kind,tick)
    SELECT operation,generation,'started',CAST(unixepoch('subsec')*1000 AS INTEGER)
    FROM tickets WHERE operation=NEW.operation ORDER BY serial DESC LIMIT 1;
  INSERT INTO facts(operation,generation,kind,tick)
    SELECT operation,generation,'received',tick FROM facts WHERE id=last_insert_rowid();
  INSERT INTO recovery_ids VALUES(NEW.operation,last_insert_rowid(),NEW.id);
  UPDATE leases SET state='received' WHERE task=NEW.operation AND state='pending';
  UPDATE observed SET tick=CAST(unixepoch('subsec')*1000 AS INTEGER);
END;
