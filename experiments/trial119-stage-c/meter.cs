// Issue #119, experiment 2, stage C: the measuring tool. Runs outside the container and reads the CPU time and the memory of every process in it.
// Asks the container's job object which processes are in it: for new ones every 50 ms, and with their memory twice a second. Without the job object it ends at once, and nothing is measured.
// Keeps a handle to each process of the container, so that its final CPU time can be read after its end, and writes one JSON record per line to a file.
// Nothing of a process is read before its handle has shown that it is in the job. It never reads a command line. Of the path of a program it keeps only which of the given fragments it contains. Arguments: output file, job object, then <word>=<fragment of a path>...
// Commands on its standard input: "mark <name>", "check", "stop". It answers "ok <command>" when the record is in the file.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

public struct Row { public int Pid; public long Made, Cpu, Private, Commit; } // Times in 100 ns.
/// What is asked of Windows about one process. Replaced in the tests, so that a reused number or a process that is just gone can be shown to the tracker.
public interface IWindows {
  List<Row> List();
  List<int> Numbers(); // Of the processes in the job.
  IntPtr Open(int pid);
  bool Times(IntPtr handle, out long made, out long ended, out long cpu);
  bool InJob(IntPtr handle);
  int Parent(IntPtr handle);
  string Path(IntPtr handle);
  void Close(IntPtr handle);
}

public class Tracked { public int Id, Pid, Parent; public long Made, Ended, Cpu, Private, Commit; public IntPtr Handle; public bool Alive, Seen; }

/// Keeps the processes of the container apart from all others. A process is its number together with the time when it was made.
public class Tracker {
  readonly IWindows windows; readonly Action<string> write; readonly Func<string, string> place;
  readonly Dictionary<string, Tracked> ours = new Dictionary<string, Tracked>();
  readonly Dictionary<int, Tracked> latest = new Dictionary<int, Tracked>();
  readonly Dictionary<string, int> refused = new Dictionary<string, int>();
  public List<Tracked> All = new List<Tracked>();
  public Tracker(IWindows windows, Action<string> write, Func<string, string> place) { this.windows = windows; this.write = write; this.place = place; }
  static string Key(int pid, long made) { return pid + "|" + made; }

  public void Look(string at) {
    List<Row> rows = windows.List(); HashSet<int> inside = new HashSet<int>(windows.Numbers()); List<Row> fresh = new List<Row>();
    foreach (Tracked one in All) one.Seen = false;
    foreach (Row row in rows) {
      Tracked one; if (ours.TryGetValue(Key(row.Pid, row.Made), out one)) Update(one, row); else if (inside.Contains(row.Pid)) fresh.Add(row);
    }
    // The ends first: whether a new process can be a child of one that is gone depends on when that one ended.
    foreach (Tracked one in All) if (one.Alive && !one.Seen) {
      long made, ended, cpu; bool final = windows.Times(one.Handle, out made, out ended, out cpu) && Take(one, ended, cpu);
      one.Alive = false; one.Private = one.Commit = 0; windows.Close(one.Handle); one.Handle = IntPtr.Zero;
      write("{\"t\":\"exit\",\"at\":" + at + ",\"n\":" + one.Id + ",\"cpu\":" + Text.Ms(one.Cpu) + ",\"final\":" + (final ? "true" : "false") + "}");
    }
    List<Tracked> added = Add(fresh.ConvertAll(delegate(Row row) { return row.Pid; }), delegate { return at; });
    foreach (Row row in fresh) { Tracked one = added.Find(delegate(Tracked a) { return a.Pid == row.Pid && a.Made == row.Made; }); if (one != null) Update(one, row);
      else { int times; string key = Key(row.Pid, row.Made); refused.TryGetValue(key, out times); refused[key] = ++times; if (times == 2) write("{\"t\":\"lost\",\"at\":" + at + "}"); } // In the job and in the list, twice, and still not to be opened.
    }
  }
  /// A cheap look between two lists, for processes that do not live until the next one. While a handle is open, Windows gives the number to nobody else.
  public void Glance(Func<string> now) { Add(windows.Numbers().FindAll(delegate(int pid) { Tracked one; return !(latest.TryGetValue(pid, out one) && one.Alive); }), now); }
  /// Opens each, and keeps those that are in the job. One handle answers everything, so that a number that is given again cannot mix two processes.
  List<Tracked> Add(List<int> pids, Func<string> now) {
    List<Tracked> added = new List<Tracked>();
    foreach (int pid in pids) {
      IntPtr handle = windows.Open(pid); long made, ended, cpu; if (handle == IntPtr.Zero) continue;
      if (!windows.Times(handle, out made, out ended, out cpu) || !windows.InJob(handle) || ours.ContainsKey(Key(pid, made))) { windows.Close(handle); continue; }
      added.Add(new Tracked { Pid = pid, Made = made, Cpu = cpu, Handle = handle, Alive = true });
    }
    added.Sort(delegate(Tracked a, Tracked b) { return a.Made.CompareTo(b.Made); }); // A parent comes before its child, whatever the order of the list is.
    foreach (Tracked one in added) {
      Tracked parent; // Only a parent that lived when the child was made. Its number may belong to another process by now.
      if (!latest.TryGetValue(windows.Parent(one.Handle), out parent) || parent.Made > one.Made || (!parent.Alive && parent.Ended != 0 && parent.Ended < one.Made)) parent = null;
      string path = windows.Path(one.Handle); one.Id = All.Count; one.Parent = parent == null ? -1 : parent.Id;
      ours[Key(one.Pid, one.Made)] = one; latest[one.Pid] = one; All.Add(one);
      write("{\"t\":\"new\",\"at\":" + now() + ",\"n\":" + one.Id + ",\"pid\":" + one.Pid + ",\"made\":" + Text.Unix(one.Made) + ",\"parent\":" + one.Parent + ",\"name\":" + Text.Quote(path == null ? "" : path.Substring(path.LastIndexOf('\\') + 1))
        + ",\"place\":" + Text.Quote(path == null ? "none" : place(path)) + "}");
    }
    return added;
  }
  static void Update(Tracked one, Row row) { one.Seen = true; one.Cpu = Math.Max(one.Cpu, row.Cpu); one.Private = row.Private; one.Commit = row.Commit; }
  static bool Take(Tracked one, long ended, long cpu) { one.Ended = ended; one.Cpu = Math.Max(one.Cpu, cpu); return ended != 0; }

  public string Alive() {
    StringBuilder text = new StringBuilder("[");
    foreach (Tracked one in All) if (one.Alive) text.Append(text.Length > 1 ? "," : "").Append("[" + one.Id + "," + Text.Ms(one.Cpu) + "," + one.Private + "," + one.Commit + "]");
    return text.Append("]").ToString();
  }
}

public static class Text {
  public static string Ms(long ticks) { return (ticks / 10000.0).ToString("F1", CultureInfo.InvariantCulture); }
  public static string Unix(long fileTime) { return ((fileTime - 116444736000000000L) / 10000).ToString(CultureInfo.InvariantCulture); }
  public static string Quote(string value) { // Names of programs only; anything unusual becomes "?".
    StringBuilder text = new StringBuilder("\"");
    foreach (char one in value) text.Append(char.IsLetterOrDigit(one) && one < 128 || " ._-+()[]".IndexOf(one) >= 0 ? one : '?');
    return text.Append("\"").ToString();
  }
}

public class Real : IWindows {
  [DllImport("ntdll")] static extern int NtQuerySystemInformation(int kind, IntPtr buffer, int size, out int need);
  [DllImport("ntdll")] static extern int NtOpenJobObject(out IntPtr handle, int access, ref Attributes attributes);
  [DllImport("kernel32", SetLastError = true)] static extern IntPtr OpenProcess(int access, bool inherit, int pid);
  [DllImport("kernel32")] static extern bool GetProcessTimes(IntPtr handle, out long made, out long ended, out long kernel, out long user);
  [DllImport("kernel32")] static extern bool CloseHandle(IntPtr handle);
  [DllImport("kernel32")] static extern bool IsProcessInJob(IntPtr process, IntPtr job, out bool inside);
  [DllImport("kernel32", CharSet = CharSet.Unicode)] static extern bool QueryFullProcessImageNameW(IntPtr handle, int native, StringBuilder text, ref int size);
  [DllImport("ntdll")] static extern int NtQueryInformationProcess(IntPtr handle, int kind, IntPtr buffer, int size, out int need);
  [DllImport("kernel32", SetLastError = true)] static extern bool QueryInformationJobObject(IntPtr job, int kind, IntPtr buffer, int size, IntPtr need);
  [DllImport("kernel32")] static extern bool K32GetPerformanceInfo(ref Performance info, int size);
  [DllImport("kernel32")] static extern bool K32GetProcessMemoryInfo(IntPtr handle, ref Memory info, int size);
  [StructLayout(LayoutKind.Sequential)] struct Attributes { public int Length; public IntPtr Root, Name; public int Flags; public IntPtr Security, Quality; }
  [StructLayout(LayoutKind.Sequential)] struct Words { public ushort Length, Maximum; public IntPtr Buffer; }
  [StructLayout(LayoutKind.Sequential)] struct Performance { public int Size; public IntPtr CommitTotal, CommitLimit, CommitPeak, PhysicalTotal, PhysicalAvailable, Cache, KernelTotal, KernelPaged, KernelNonpaged, Page; public int Handles, Processes, Threads; }
  [StructLayout(LayoutKind.Sequential)] struct Memory { public int Size, Faults; public IntPtr PeakSet, Set, A, B, C, D, Pagefile, PeakPagefile, PrivateUsage, PrivateSet; public long SharedCommit; }
  IntPtr buffer = Marshal.AllocHGlobal(1 << 20); int size = 1 << 20;
  readonly IntPtr job, room = Marshal.AllocHGlobal(256); readonly int page;
  IntPtr numbers = Marshal.AllocHGlobal(4096); int room2 = 4096;
  public readonly int JobStatus = -1;
  public Real(string name) {
    Performance info = new Performance(); info.Size = Marshal.SizeOf(info); K32GetPerformanceInfo(ref info, info.Size); page = info.Page.ToInt32();
    Words words = new Words { Length = (ushort)(name.Length * 2), Maximum = (ushort)(name.Length * 2 + 2), Buffer = Marshal.StringToHGlobalUni(name) };
    IntPtr place = Marshal.AllocHGlobal(Marshal.SizeOf(words)); Marshal.StructureToPtr(words, place, false);
    Attributes attributes = new Attributes { Name = place }; attributes.Length = Marshal.SizeOf(attributes);
    JobStatus = NtOpenJobObject(out job, 4, ref attributes); // 4: to ask, not to change.
    if (JobStatus != 0) job = IntPtr.Zero;
  }
  public bool HasJob { get { return job != IntPtr.Zero; } }
  public List<Row> List() { // SYSTEM_PROCESS_INFORMATION as 64-bit Windows lays it out.
    int need;
    for (int status; (status = NtQuerySystemInformation(5, buffer, size, out need)) != 0;) {
      if (status != unchecked((int)0xC0000004)) throw new Exception("list");
      Marshal.FreeHGlobal(buffer); size = need + (1 << 18); buffer = Marshal.AllocHGlobal(size);
    }
    List<Row> rows = new List<Row>();
    for (long at = buffer.ToInt64(); ;) {
      IntPtr one = new IntPtr(at);
      rows.Add(new Row { Private = Marshal.ReadInt64(one, 8), Made = Marshal.ReadInt64(one, 32), Cpu = Marshal.ReadInt64(one, 40) + Marshal.ReadInt64(one, 48), Pid = (int)Marshal.ReadInt64(one, 80), Commit = Marshal.ReadInt64(one, 200) });
      int next = Marshal.ReadInt32(one, 0); if (next == 0) return rows; at += next;
    }
  }
  public List<int> Numbers() {
    List<int> all = new List<int>();
    while (!QueryInformationJobObject(job, 3, numbers, room2, IntPtr.Zero)) { // Too many for the room: more of it.
      if (Marshal.GetLastWin32Error() != 234 || room2 > 1 << 20) return all;
      Marshal.FreeHGlobal(numbers); room2 *= 2; numbers = Marshal.AllocHGlobal(room2);
    }
    for (int i = 0, count = Marshal.ReadInt32(numbers, 4); i < count; i++) all.Add((int)Marshal.ReadInt64(numbers, 8 + 8 * i));
    return all;
  }
  public int Parent(IntPtr handle) { int need; return NtQueryInformationProcess(handle, 0, room, 48, out need) == 0 ? (int)Marshal.ReadInt64(room, 40) : -1; }
  public IntPtr Open(int pid) { return OpenProcess(0x1000, false, pid); } // Limited information only.
  public bool Times(IntPtr handle, out long made, out long ended, out long cpu) { long kernel, user; bool ok = GetProcessTimes(handle, out made, out ended, out kernel, out user); cpu = kernel + user; return ok; }
  public bool InJob(IntPtr handle) { bool inside; return IsProcessInJob(handle, job, out inside) && inside; }
  public string Path(IntPtr handle) { StringBuilder text = new StringBuilder(2048); int length = 2048; return QueryFullProcessImageNameW(handle, 1, text, ref length) ? text.ToString() : null; }
  public void Close(IntPtr handle) { CloseHandle(handle); }
  /// CPU time and number of all processes that the job ever had, also of those that ended unseen.
  public string Job() {
    if (!QueryInformationJobObject(job, 1, room, 48, IntPtr.Zero)) return "null";
    return "{\"cpu\":" + Text.Ms(Marshal.ReadInt64(room, 0) + Marshal.ReadInt64(room, 8)) + ",\"total\":" + Marshal.ReadInt32(room, 36) + ",\"active\":" + Marshal.ReadInt32(room, 40) + "}";
  }
  public string Machine() {
    Performance info = new Performance(); info.Size = Marshal.SizeOf(info); K32GetPerformanceInfo(ref info, info.Size);
    return "{\"commit\":" + info.CommitTotal.ToInt64() * page + ",\"limit\":" + info.CommitLimit.ToInt64() * page + ",\"free\":" + info.PhysicalAvailable.ToInt64() * page + "}";
  }
  /// The official values of one process: private working set and private commit. Null where this Windows does not give both.
  public long[] Official(IntPtr handle) {
    Memory info = new Memory(); info.Size = Marshal.SizeOf(info);
    return K32GetProcessMemoryInfo(handle, ref info, info.Size) ? new long[] { info.PrivateSet.ToInt64(), info.PrivateUsage.ToInt64() } : null;
  }
}

public static class Meter {
  public static int Main(string[] args) {
    Stopwatch clock = Stopwatch.StartNew();
    Func<string> now = delegate { return clock.Elapsed.TotalMilliseconds.ToString("F1", CultureInfo.InvariantCulture); };
    Real windows = new Real(args[1]);
    if (!windows.HasJob) { Console.WriteLine("no-job " + windows.JobStatus.ToString("x")); return 3; }
    Queue<string> orders = new Queue<string>(); AutoResetEvent told = new AutoResetEvent(false);
    Thread reader = new Thread(delegate() { string line; do { line = Console.In.ReadLine(); lock (orders) orders.Enqueue(line ?? "stop"); told.Set(); } while (line != null && line != "stop"); });
    reader.IsBackground = true; reader.Start(); // The end of the input stops it too: no tool stays behind alone.
    using (StreamWriter file = new StreamWriter(args[0], false, new UTF8Encoding(false))) {
      Func<string, string> place = delegate(string path) {
        for (int i = 2; i < args.Length; i++) { int cut = args[i].IndexOf('='); if (path.IndexOf(args[i].Substring(cut + 1), StringComparison.OrdinalIgnoreCase) >= 0) return args[i].Substring(0, cut); }
        return "other";
      };
      Tracker tracker = new Tracker(windows, file.WriteLine, place);
      Process self = Process.GetCurrentProcess();
      // One look, and right after it the totals. "at" is when the look began, "width" how long all of it took.
      Action<string, string> record = delegate(string kind, string more) {
        double begun = clock.Elapsed.TotalMilliseconds; string at = now(), utc = Text.Unix(DateTime.UtcNow.ToFileTimeUtc());
        tracker.Look(at); string job = windows.Job(); double width = clock.Elapsed.TotalMilliseconds - begun;
        file.WriteLine("{\"t\":\"" + kind + "\"" + more + ",\"at\":" + at + ",\"utc\":" + utc + ",\"width\":" + width.ToString("F1", CultureInfo.InvariantCulture) + ",\"job\":" + job + ",\"machine\":" + windows.Machine() + ",\"tool\":" + Text.Ms(self.TotalProcessorTime.Ticks) + ",\"p\":" + tracker.Alive() + "}");
      };
      Console.WriteLine("ready");
      for (long tick = 0; ; ) {
        string order = null; lock (orders) if (orders.Count > 0) order = orders.Dequeue();
        if (order != null) {
          string[] words = order.Split(' ');
          if (words[0] == "mark") record("mark", ",\"name\":" + Text.Quote(words[1]));
          else if (words[0] == "check") for (int i = 0; i < 5; i++) Check(tracker, windows, file, now); // A process that changes just then is compared at a quieter moment.
          file.Flush(); Console.WriteLine("ok " + words[0]);
          if (words[0] == "stop") return 0;
          continue;
        }
        long wait = tick * 500 - clock.ElapsedMilliseconds;
        if (wait > 0) { tracker.Glance(now); told.WaitOne((int)Math.Min(wait, 50)); continue; }
        if (tick % 2 == 0) { record("s", ""); self.Refresh(); } else tracker.Look(now());
        if (tick % 20 == 0) file.Flush();
        tick = Math.Max(tick + 1, clock.ElapsedMilliseconds / 500); // What was missed is not made up for: the gap stays visible.
      }
    }
  }
  /// Each value of the list beside the official one, between two looks: what lies between them, or next to them, agrees.
  static void Check(Tracker tracker, Real windows, StreamWriter file, Func<string> now) {
    tracker.Look(now());
    List<object[]> first = new List<object[]>();
    foreach (Tracked one in tracker.All) if (one.Alive) first.Add(new object[] { one, one.Private, one.Commit, windows.Official(one.Handle) });
    tracker.Look(now());
    StringBuilder text = new StringBuilder();
    foreach (object[] row in first) { Tracked one = (Tracked)row[0]; long[] official = (long[])row[3]; if (one.Alive) text.Append((text.Length > 0 ? "," : "") + "[" + one.Id + "," + row[1] + "," + row[2] + "," + (official == null ? "null,null" : official[0] + "," + official[1]) + "," + one.Private + "," + one.Commit + "]"); }
    file.WriteLine("{\"t\":\"check\",\"at\":" + now() + ",\"p\":[" + text + "]}");
  }
}
