// Only for a disposable, pinned upstream checkout. No installation or T3 settings.
import {execFileSync} from "node:child_process";
import {readFileSync, writeFileSync, mkdirSync, copyFileSync, lstatSync, realpathSync} from "node:fs";
import {join, resolve} from "node:path";

const [dir, environmentId, projectId, threadId] = process.argv.slice(2);
if (!dir || ![environmentId,projectId,threadId].every(id => id && /^[a-zA-Z0-9._:-]{1,160}$/.test(id)))
  throw Error("usage: node uncode/assemble.mjs checkout environmentId projectId threadId");
const root = resolve(dir);
const git = (...args) => execFileSync("git", ["--no-optional-locks","-C",root,...args], {encoding:"utf8"}).trim();
if (realpathSync(root) !== root || resolve(git("rev-parse","--show-toplevel")) !== root ||
    git("status","--porcelain","--untracked-files=all"))
  throw Error("expected clean checkout root");
if (git("rev-parse","HEAD") !== "54edf6af83e72fefa86c2977afdd762b9075101c")
  throw Error("expected T3 Code v0.1.18");
const path = "apps/web/src/components/ThreadRouteView.tsx";
const file = join(root,path), dest = join(root,"apps/web/src/components/uncode");
let parent = root;
for (const component of path.split("/")) {
  parent = join(parent,component);
  const stat = lstatSync(parent);
  if (stat.isSymbolicLink() || (parent === file ? !stat.isFile() || stat.nlink !== 1 : !stat.isDirectory()))
    throw Error("unsafe checkout path");
}
if (lstatSync(dest,{throwIfNoEntry:false})) throw Error("destination exists");
const anchor = "{background ? null : redirect}";
const original = git("show","HEAD:"+path);
const patched = 'import { Uncode } from "./uncode/Uncode.jsx";\n' + original.replace(anchor,
  anchor + `
      <Uncode route={serverThreadRef}
        offline={environmentUnreachable || offShellBlocked}
        failure={serverThreadShell?.deletedAt ? "revoked" : loadFailure ? "connection-unavailable" : undefined}
        blocked={background || navigating || poppedOut || hiddenByTagFilter || !!draftThread ||
          !!serverThreadDraftId} />`);
const current = readFileSync(file,"utf8").replaceAll("\r\n","\n").trim();
if (!original.includes(anchor) || current !== original)
  throw Error("unexpected route edits");
mkdirSync(dest);
for (const name of ["board.mjs","panel.mjs","subscription.mjs","Uncode.jsx"])
  copyFileSync(new URL(name, import.meta.url), join(dest,name));
writeFileSync(join(dest,"target.json"), JSON.stringify({environmentId,projectId,threadId}));
writeFileSync(file,patched+"\n");
