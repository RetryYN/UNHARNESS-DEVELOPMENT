// The complete network surface of the browser trial. Everything else is blocked.
export const origin = "https://fixture.invalid";

export function answer(input, {data, offline = false} = {}) {
  const url = new URL(input);
  if (url.origin !== origin) return {blocked: "external"};
  const path = url.pathname;
  if (path === "/app/data.json") return {json: data};
  if (path === "/api/schedule") return {json: {schedule: ["waiting", "booked", "custom"].map((status, i) =>
    ({id: String(i), at: `2026-12-24 10:0${i}`, status, title: "状態の確認に使う長い見出し".repeat(4)}))}};
  const bundle = path.match(/^\/(app|preview)\/bundle\.(js|css)$/);
  if (bundle) return {path: `dist/${bundle[1]}.${bundle[2]}`};
  if (/^\/(app|preview)\/index\.html$/.test(path)) return {path: "sample/index.html"};
  if (/^\/card\.(html|css|js)$/.test(path)) return {path: "sample" + path};
  if (/^\/media\/test_(wide|tall)\.(webm|mp4|webp)$/.test(path))
    return offline && !path.endsWith(".webp") ? {blocked: "offline"} : {path: path.slice(1)};
  return {blocked: "unexpected"};
}
