// Crash only this disposable receiver after all inserts and before SQLite COMMIT.
import {DatabaseSync} from "node:sqlite";
const exec = DatabaseSync.prototype.exec;
DatabaseSync.prototype.exec = function(sql: string) {
  if (sql === "COMMIT") process.exit(71);
  return exec.call(this, sql);
};
await import("./bridge.ts");
