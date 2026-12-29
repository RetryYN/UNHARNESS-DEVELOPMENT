// Keep the original trial status and avoid printing URLs from Playwright errors.
export async function cleanup(browser, stop, status = process, report = console.error) {
  const failures = [];
  try { await browser.close(); } catch { failures.push("browser"); }
  try { await stop(); } catch { failures.push("server"); }
  if (failures.length) {
    status.exitCode ||= 2;
    report("cleanup failed", ...failures);
  }
}
