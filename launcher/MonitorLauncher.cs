using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Management;
using System.Net;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

namespace MonitorDePreciosLauncher
{
    internal static class AppConfig
    {
        public const string DefaultProjectDir = @"C:\Users\asusr\.gemini\antigravity\scratch\monitor-precios";
        public const int Port = 8765;
        public const string PanelUrl = "http://127.0.0.1:8765";
        public const string HealthUrl = "http://127.0.0.1:8765/api/health";
        public const string StatusUrl = "http://127.0.0.1:8765/api/status";
        public const string ShutdownUrl = "http://127.0.0.1:8765/api/internal/shutdown";
        public const string MutexName = @"Local\MonitorDePrecios_Launcher_Mutex_8765";
        public const string ReadyEventName = @"Local\MonitorDePrecios_Launcher_Ready_8765";
        public const string StopEventName = @"Local\MonitorDePrecios_Launcher_Stop_8765";
        public const string AppTitle = "Monitor de Precios";
        public const int StartupTimeoutMs = 30000;
        public const int GracefulShutdownWaitMs = 4500;
        public const int PollIntervalMs = 250;
        public const int ShutdownToastMs = 1500;
        public const int LogRingCapacity = 30;
        public const long MaxLauncherLogBytes = 5L * 1024L * 1024L;
        public const int MaxAutoRestarts = 3;
        public const int CrashWindowMinutes = 5;

        public static string ResolveProjectDir()
        {
            string baseDir = AppDomain.CurrentDomain.BaseDirectory;
            string[] candidates = new string[3];
            candidates[0] = baseDir;
            try
            {
                DirectoryInfo parent = Directory.GetParent(baseDir.TrimEnd('\\', '/'));
                candidates[1] = parent != null ? parent.FullName : null;
            }
            catch
            {
                candidates[1] = null;
            }
            candidates[2] = DefaultProjectDir;

            for (int i = 0; i < candidates.Length; i++)
            {
                string dir = candidates[i];
                if (string.IsNullOrEmpty(dir))
                {
                    continue;
                }
                string mainPy = Path.Combine(dir, "app", "main.py");
                string venvPy = Path.Combine(dir, ".venv", "Scripts", "python.exe");
                if (File.Exists(mainPy) && File.Exists(venvPy))
                {
                    return Path.GetFullPath(dir);
                }
            }
            return null;
        }
    }

    internal static class TcpPortHelper
    {
        private const int AF_INET = 2;
        private const int AF_INET6 = 23;
        private const int TCP_TABLE_OWNER_PID_LISTENER = 3;
        private const int ERROR_INSUFFICIENT_BUFFER = 122;

        [DllImport("iphlpapi.dll", SetLastError = true)]
        private static extern uint GetExtendedTcpTable(
            IntPtr pTcpTable,
            ref int dwOutBufLen,
            bool sort,
            int ipVersion,
            int tblClass,
            uint reserved);

        [StructLayout(LayoutKind.Sequential)]
        private struct MIB_TCPROW_OWNER_PID
        {
            public uint state;
            public uint localAddr;
            public uint localPort;
            public uint remoteAddr;
            public uint remotePort;
            public uint owningPid;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct MIB_TCP6ROW_OWNER_PID
        {
            [MarshalAs(UnmanagedType.ByValArray, SizeConst = 16)]
            public byte[] localAddr;
            public uint localScopeId;
            public uint localPort;
            [MarshalAs(UnmanagedType.ByValArray, SizeConst = 16)]
            public byte[] remoteAddr;
            public uint remoteScopeId;
            public uint remotePort;
            public uint state;
            public uint owningPid;
        }

        private static int DecodePort(uint rawPort)
        {
            return ((int)(rawPort & 0xFF) << 8) | (int)((rawPort >> 8) & 0xFF);
        }

        private static void CollectPidsForFamily(int port, int ipVersion, List<int> pids)
        {
            int bufferSize = 0;
            uint res = GetExtendedTcpTable(IntPtr.Zero, ref bufferSize, true, ipVersion, TCP_TABLE_OWNER_PID_LISTENER, 0);
            if (res != ERROR_INSUFFICIENT_BUFFER && res != 0)
            {
                return;
            }
            if (bufferSize <= 0)
            {
                return;
            }

            int allocSize = bufferSize + 4096;
            for (int attempt = 0; attempt < 5; attempt++)
            {
                IntPtr tablePtr = Marshal.AllocHGlobal(allocSize);
                try
                {
                    int outSize = allocSize;
                    res = GetExtendedTcpTable(tablePtr, ref outSize, true, ipVersion, TCP_TABLE_OWNER_PID_LISTENER, 0);
                    if (res == ERROR_INSUFFICIENT_BUFFER)
                    {
                        allocSize = Math.Max(outSize, allocSize) + 4096;
                        continue;
                    }
                    if (res != 0)
                    {
                        return;
                    }

                    int rowCount = Marshal.ReadInt32(tablePtr);
                    IntPtr rowPtr = new IntPtr(tablePtr.ToInt64() + Marshal.SizeOf(typeof(uint)));
                    if (ipVersion == AF_INET)
                    {
                        int rowSize = Marshal.SizeOf(typeof(MIB_TCPROW_OWNER_PID));
                        for (int i = 0; i < rowCount; i++)
                        {
                            MIB_TCPROW_OWNER_PID row = (MIB_TCPROW_OWNER_PID)Marshal.PtrToStructure(rowPtr, typeof(MIB_TCPROW_OWNER_PID));
                            if (DecodePort(row.localPort) == port)
                            {
                                int pid = (int)row.owningPid;
                                if (pid > 0 && !pids.Contains(pid))
                                {
                                    pids.Add(pid);
                                }
                            }
                            rowPtr = new IntPtr(rowPtr.ToInt64() + rowSize);
                        }
                    }
                    else
                    {
                        int rowSize = Marshal.SizeOf(typeof(MIB_TCP6ROW_OWNER_PID));
                        for (int i = 0; i < rowCount; i++)
                        {
                            MIB_TCP6ROW_OWNER_PID row = (MIB_TCP6ROW_OWNER_PID)Marshal.PtrToStructure(rowPtr, typeof(MIB_TCP6ROW_OWNER_PID));
                            if (DecodePort(row.localPort) == port)
                            {
                                int pid = (int)row.owningPid;
                                if (pid > 0 && !pids.Contains(pid))
                                {
                                    pids.Add(pid);
                                }
                            }
                            rowPtr = new IntPtr(rowPtr.ToInt64() + rowSize);
                        }
                    }
                    return;
                }
                finally
                {
                    Marshal.FreeHGlobal(tablePtr);
                }
            }
        }

        public static List<int> GetListeningPids(int port)
        {
            List<int> pids = new List<int>();
            CollectPidsForFamily(port, AF_INET, pids);
            CollectPidsForFamily(port, AF_INET6, pids);
            return pids;
        }
    }

    internal sealed class ChildProcessJob : IDisposable
    {
        private const int JobObjectExtendedLimitInformation = 9;
        private const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000;

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern IntPtr CreateJobObject(IntPtr lpJobAttributes, string lpName);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool SetInformationJobObject(
            IntPtr hJob,
            int infoType,
            IntPtr lpJobObjectInfo,
            uint cbJobObjectInfoLength);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool AssignProcessToJobObject(IntPtr hJob, IntPtr hProcess);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr hObject);

        [StructLayout(LayoutKind.Sequential)]
        private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
        {
            public long PerProcessUserTimeLimit;
            public long PerJobUserTimeLimit;
            public uint LimitFlags;
            public UIntPtr MinimumWorkingSetSize;
            public UIntPtr MaximumWorkingSetSize;
            public uint ActiveProcessLimit;
            public UIntPtr Affinity;
            public uint PriorityClass;
            public uint SchedulingClass;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct IO_COUNTERS
        {
            public ulong ReadOperationCount;
            public ulong WriteOperationCount;
            public ulong OtherOperationCount;
            public ulong ReadTransferCount;
            public ulong WriteTransferCount;
            public ulong OtherTransferCount;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        {
            public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
            public IO_COUNTERS IoInfo;
            public UIntPtr ProcessMemoryLimit;
            public UIntPtr JobMemoryLimit;
            public UIntPtr PeakProcessMemoryUsed;
            public UIntPtr PeakJobMemoryUsed;
        }

        private IntPtr _handle = IntPtr.Zero;

        public ChildProcessJob()
        {
            try
            {
                _handle = CreateJobObject(IntPtr.Zero, null);
                if (_handle == IntPtr.Zero)
                {
                    return;
                }

                JOBOBJECT_EXTENDED_LIMIT_INFORMATION info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
                info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;

                int size = Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
                IntPtr infoPtr = Marshal.AllocHGlobal(size);
                try
                {
                    Marshal.StructureToPtr(info, infoPtr, false);
                    if (!SetInformationJobObject(_handle, JobObjectExtendedLimitInformation, infoPtr, (uint)size))
                    {
                        CloseHandle(_handle);
                        _handle = IntPtr.Zero;
                    }
                }
                finally
                {
                    Marshal.FreeHGlobal(infoPtr);
                }
            }
            catch
            {
                _handle = IntPtr.Zero;
            }
        }

        public void Attach(Process process)
        {
            if (_handle == IntPtr.Zero || process == null)
            {
                return;
            }
            try
            {
                AssignProcessToJobObject(_handle, process.Handle);
            }
            catch
            {
                // Best-effort only
            }
        }

        public void Dispose()
        {
            if (_handle != IntPtr.Zero)
            {
                try
                {
                    CloseHandle(_handle);
                }
                catch
                {
                }
                _handle = IntPtr.Zero;
            }
        }
    }

    internal static class HttpHelper
    {
        private static string GetBody(string url, int timeoutMs)
        {
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
                req.Method = "GET";
                req.Proxy = null;
                req.Timeout = timeoutMs;
                req.ReadWriteTimeout = timeoutMs;
                req.KeepAlive = false;

                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                {
                    if (resp.StatusCode != HttpStatusCode.OK)
                    {
                        return null;
                    }
                    Stream stream = resp.GetResponseStream();
                    if (stream == null)
                    {
                        return "";
                    }
                    using (StreamReader reader = new StreamReader(stream, Encoding.UTF8))
                    {
                        return reader.ReadToEnd();
                    }
                }
            }
            catch
            {
                return null;
            }
        }

        public static string ProbeHealth()
        {
            return GetBody(AppConfig.HealthUrl, 1500);
        }

        public static string ProbeServerStatus()
        {
            return GetBody(AppConfig.StatusUrl, 1500);
        }

        public static bool LooksLikeHealthResponse(string body)
        {
            if (string.IsNullOrEmpty(body))
            {
                return false;
            }
            bool hasApp = body.IndexOf("monitor-precios", StringComparison.OrdinalIgnoreCase) >= 0;
            bool hasOk = body.IndexOf("\"ok\":true", StringComparison.OrdinalIgnoreCase) >= 0
                || body.IndexOf("\"ok\": true", StringComparison.OrdinalIgnoreCase) >= 0;
            return hasApp && hasOk;
        }

        public static bool LooksLikeMonitorResponse(string body)
        {
            if (LooksLikeHealthResponse(body))
            {
                return true;
            }
            if (string.IsNullOrEmpty(body))
            {
                return false;
            }
            return body.IndexOf("\"runtime\"", StringComparison.OrdinalIgnoreCase) >= 0
                && body.IndexOf("\"stores\"", StringComparison.OrdinalIgnoreCase) >= 0;
        }

        public static bool RequestGracefulShutdown(string token)
        {
            if (string.IsNullOrEmpty(token))
            {
                return false;
            }
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(AppConfig.ShutdownUrl);
                req.Method = "POST";
                req.Proxy = null;
                req.Timeout = 2500;
                req.ReadWriteTimeout = 2500;
                req.KeepAlive = false;
                req.ContentLength = 0;
                req.Headers.Add("X-Shutdown-Token", token);

                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                {
                    return resp.StatusCode == HttpStatusCode.OK;
                }
            }
            catch
            {
                return false;
            }
        }
    }

    internal enum TrayState
    {
        Starting,
        Active,
        Stopped
    }

    internal sealed class IconFactory : IDisposable
    {
        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool DestroyIcon(IntPtr hIcon);

        private readonly List<IntPtr> _nativeHandles = new List<IntPtr>();
        public Icon StartingIcon { get; private set; }
        public Icon ActiveIcon { get; private set; }
        public Icon StoppedIcon { get; private set; }

        public IconFactory()
        {
            StartingIcon = CreateStatusIcon(ColorTranslator.FromHtml("#f59e0b"));
            ActiveIcon = CreateStatusIcon(ColorTranslator.FromHtml("#22c55e"));
            StoppedIcon = CreateStatusIcon(ColorTranslator.FromHtml("#64748b"));
        }

        private Icon CreateStatusIcon(Color statusColor)
        {
            const int size = 32;
            using (Bitmap bmp = new Bitmap(size, size, System.Drawing.Imaging.PixelFormat.Format32bppArgb))
            {
                using (Graphics g = Graphics.FromImage(bmp))
                {
                    g.SmoothingMode = SmoothingMode.AntiAlias;
                    g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                    g.PixelOffsetMode = PixelOffsetMode.HighQuality;
                    g.Clear(Color.Transparent);

                    float pad = 1.5f;
                    float tile = size - (pad * 2f);
                    float radius = 7f;
                    using (GraphicsPath path = CreateRoundedRect(pad, pad, tile, tile, radius))
                    {
                        using (SolidBrush bg = new SolidBrush(ColorTranslator.FromHtml("#0c0f14")))
                        {
                            g.FillPath(bg, path);
                        }
                        using (Pen border = new Pen(ColorTranslator.FromHtml("#252f3f"), 1.5f))
                        {
                            g.DrawPath(border, path);
                        }
                    }

                    PointF[] pts = new PointF[4];
                    pts[0] = new PointF(6.5f, 10.0f);
                    pts[1] = new PointF(13.0f, 16.0f);
                    pts[2] = new PointF(17.5f, 12.2f);
                    pts[3] = new PointF(23.5f, 21.0f);

                    using (Pen linePen = new Pen(ColorTranslator.FromHtml("#38bdf8"), 2.8f))
                    {
                        linePen.StartCap = LineCap.Round;
                        linePen.EndCap = LineCap.Round;
                        linePen.LineJoin = LineJoin.Round;
                        g.DrawLines(linePen, pts);
                    }

                    float dotDiameter = 10.5f;
                    float dotX = size - dotDiameter - 1.0f;
                    float dotY = size - dotDiameter - 1.0f;
                    using (SolidBrush ringBrush = new SolidBrush(ColorTranslator.FromHtml("#0c0f14")))
                    {
                        g.FillEllipse(ringBrush, dotX - 2.0f, dotY - 2.0f, dotDiameter + 4.0f, dotDiameter + 4.0f);
                    }
                    using (SolidBrush dotBrush = new SolidBrush(statusColor))
                    {
                        g.FillEllipse(dotBrush, dotX, dotY, dotDiameter, dotDiameter);
                    }
                }

                IntPtr hIcon = bmp.GetHicon();
                _nativeHandles.Add(hIcon);
                return Icon.FromHandle(hIcon);
            }
        }

        private static GraphicsPath CreateRoundedRect(float x, float y, float width, float height, float radius)
        {
            GraphicsPath path = new GraphicsPath();
            float d = radius * 2f;
            path.AddArc(x, y, d, d, 180, 90);
            path.AddArc(x + width - d, y, d, d, 270, 90);
            path.AddArc(x + width - d, y + height - d, d, d, 0, 90);
            path.AddArc(x, y + height - d, d, d, 90, 90);
            path.CloseFigure();
            return path;
        }

        public void Dispose()
        {
            if (StartingIcon != null)
            {
                StartingIcon.Dispose();
                StartingIcon = null;
            }
            if (ActiveIcon != null)
            {
                ActiveIcon.Dispose();
                ActiveIcon = null;
            }
            if (StoppedIcon != null)
            {
                StoppedIcon.Dispose();
                StoppedIcon = null;
            }
            for (int i = 0; i < _nativeHandles.Count; i++)
            {
                try
                {
                    DestroyIcon(_nativeHandles[i]);
                }
                catch
                {
                }
            }
            _nativeHandles.Clear();
        }
    }

    internal static class ProcessHelper
    {
        public static bool IsMonitorPythonProcess(int pid, string projectDir)
        {
            try
            {
                using (Process p = Process.GetProcessById(pid))
                {
                    string name = p.ProcessName;
                    bool isPy = string.Equals(name, "python", StringComparison.OrdinalIgnoreCase)
                        || string.Equals(name, "pythonw", StringComparison.OrdinalIgnoreCase);
                    if (!isPy)
                    {
                        return false;
                    }
                }
            }
            catch
            {
                return false;
            }

            try
            {
                string query = string.Format("SELECT CommandLine, ExecutablePath FROM Win32_Process WHERE ProcessId = {0}", pid);
                using (ManagementObjectSearcher searcher = new ManagementObjectSearcher(query))
                using (ManagementObjectCollection results = searcher.Get())
                {
                    string normDir = string.IsNullOrEmpty(projectDir) ? "" : Path.GetFullPath(projectDir).TrimEnd('\\', '/');
                    foreach (ManagementObject obj in results)
                    {
                        string cmdLine = Convert.ToString(obj["CommandLine"]) ?? "";
                        string exePath = Convert.ToString(obj["ExecutablePath"]) ?? "";
                        if (cmdLine.IndexOf("app.main:app", StringComparison.OrdinalIgnoreCase) >= 0)
                        {
                            return true;
                        }
                        if (!string.IsNullOrEmpty(normDir) && exePath.StartsWith(normDir, StringComparison.OrdinalIgnoreCase))
                        {
                            return true;
                        }
                        if (!string.IsNullOrEmpty(normDir) && cmdLine.IndexOf(normDir, StringComparison.OrdinalIgnoreCase) >= 0)
                        {
                            return true;
                        }
                    }
                }
            }
            catch
            {
                return false;
            }

            return false;
        }

        public static string DescribePid(int pid)
        {
            try
            {
                using (Process p = Process.GetProcessById(pid))
                {
                    return string.Format("{0} (PID {1})", p.ProcessName, pid);
                }
            }
            catch
            {
                return string.Format("PID {0}", pid);
            }
        }

        public static void StopPids(List<int> pids)
        {
            if (pids == null)
            {
                return;
            }
            for (int i = 0; i < pids.Count; i++)
            {
                int pid = pids[i];
                try
                {
                    using (Process p = Process.GetProcessById(pid))
                    {
                        if (!p.HasExited)
                        {
                            p.Kill();
                            p.WaitForExit(3000);
                        }
                    }
                }
                catch
                {
                }
            }
        }

        public static bool WaitForPortFree(int port, int timeoutMs)
        {
            Stopwatch sw = Stopwatch.StartNew();
            while (sw.ElapsedMilliseconds < timeoutMs)
            {
                if (TcpPortHelper.GetListeningPids(port).Count == 0)
                {
                    return true;
                }
                Thread.Sleep(150);
            }
            return TcpPortHelper.GetListeningPids(port).Count == 0;
        }

        public static void OpenBrowser(string url)
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(url);
                psi.UseShellExecute = true;
                Process.Start(psi);
            }
            catch
            {
            }
        }

        public static void OpenLogFile(string logPath)
        {
            try
            {
                if (!File.Exists(logPath))
                {
                    string dir = Path.GetDirectoryName(logPath);
                    if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir))
                    {
                        Directory.CreateDirectory(dir);
                    }
                    File.WriteAllText(logPath, "", Encoding.UTF8);
                }
                ProcessStartInfo psi = new ProcessStartInfo("notepad.exe", "\"" + logPath + "\"");
                psi.UseShellExecute = true;
                Process.Start(psi);
            }
            catch
            {
            }
        }

        public static string GenerateShutdownToken()
        {
            byte[] buf = new byte[32];
            using (RNGCryptoServiceProvider rng = new RNGCryptoServiceProvider())
            {
                rng.GetBytes(buf);
            }
            StringBuilder sb = new StringBuilder(buf.Length * 2);
            for (int i = 0; i < buf.Length; i++)
            {
                sb.Append(buf[i].ToString("x2"));
            }
            return sb.ToString();
        }
    }

    internal sealed class MonitorAppContext : ApplicationContext
    {
        private readonly string _projectDir;
        private readonly string _pythonExe;
        private readonly string _serverLogPath;
        private readonly string _launcherLogPath;
        private readonly bool _initialOpenBrowser;
        private readonly bool _silentMode;

        private readonly Control _invoker;
        private readonly IconFactory _icons;
        private readonly NotifyIcon _notifyIcon;
        private readonly ContextMenuStrip _menu;
        private readonly ToolStripMenuItem _itemOpen;
        private readonly ToolStripMenuItem _itemRestart;
        private readonly ToolStripMenuItem _itemLog;
        private readonly ToolStripMenuItem _itemStop;
        private readonly EventWaitHandle _readyEvent;
        private readonly EventWaitHandle _stopEvent;
        private readonly Thread _stopListenerThread;
        private readonly System.Windows.Forms.Timer _shutdownTimer;

        private readonly object _logLock = new object();
        private readonly Queue<string> _logTail = new Queue<string>();
        private FileStream _logStream;
        private StreamWriter _logWriter;

        private readonly object _procLock = new object();
        private Process _serverProc;
        private ChildProcessJob _currentJob;
        private string _shutdownToken;
        private int _startGeneration = 0;

        private readonly object _crashLock = new object();
        private readonly Queue<DateTime> _recentCrashes = new Queue<DateTime>();

        private volatile bool _hasBeenReady = false;
        private volatile bool _intentionalStop = false;
        private volatile bool _shuttingDown = false;
        private volatile bool _restarting = false;
        private bool _disposed = false;

        public MonitorAppContext(
            string projectDir,
            bool openBrowserOnReady,
            bool silentMode,
            EventWaitHandle readyEvent,
            EventWaitHandle stopEvent)
        {
            _projectDir = projectDir;
            _pythonExe = Path.Combine(projectDir, ".venv", "Scripts", "python.exe");
            _serverLogPath = Path.Combine(projectDir, "data", "server.log");
            _launcherLogPath = Path.Combine(projectDir, "data", "launcher.log");
            _initialOpenBrowser = openBrowserOnReady;
            _silentMode = silentMode;
            _readyEvent = readyEvent;
            _stopEvent = stopEvent;

            _invoker = new Control();
            IntPtr handle = _invoker.Handle;
            if (handle == IntPtr.Zero)
            {
                throw new InvalidOperationException("No se pudo inicializar el hilo de interfaz.");
            }

            _icons = new IconFactory();

            _menu = new ContextMenuStrip();
            _itemOpen = new ToolStripMenuItem("Abrir panel");
            _itemOpen.Font = new Font(_itemOpen.Font, FontStyle.Bold);
            _itemOpen.Click += OnOpenPanelClick;

            _itemRestart = new ToolStripMenuItem("Reiniciar monitor");
            _itemRestart.Click += OnRestartClick;

            _itemLog = new ToolStripMenuItem("Ver log del servidor");
            _itemLog.Click += OnViewLogClick;

            _itemStop = new ToolStripMenuItem("Bajar monitor");
            _itemStop.Click += OnStopClick;

            _menu.Items.Add(_itemOpen);
            _menu.Items.Add(_itemRestart);
            _menu.Items.Add(_itemLog);
            _menu.Items.Add(new ToolStripSeparator());
            _menu.Items.Add(_itemStop);

            _notifyIcon = new NotifyIcon();
            _notifyIcon.Icon = _icons.StartingIcon;
            _notifyIcon.Text = "Monitor de Precios - Iniciando...";
            _notifyIcon.ContextMenuStrip = _menu;
            _notifyIcon.Visible = true;
            _notifyIcon.MouseClick += OnNotifyIconMouseClick;

            _shutdownTimer = new System.Windows.Forms.Timer();
            _shutdownTimer.Interval = AppConfig.ShutdownToastMs;
            _shutdownTimer.Tick += OnShutdownTimerTick;

            SystemEvents.SessionEnding += OnSessionEnding;

            _stopListenerThread = new Thread(StopListenerLoop);
            _stopListenerThread.IsBackground = true;
            _stopListenerThread.Name = "MonitorStopListener";
            _stopListenerThread.Start();

            StartServerAsync(_initialOpenBrowser);
        }

        private void StopListenerLoop()
        {
            while (!_shuttingDown)
            {
                bool signaled = false;
                try
                {
                    signaled = _stopEvent.WaitOne(250);
                }
                catch
                {
                    break;
                }
                if (_shuttingDown)
                {
                    break;
                }
                if (signaled)
                {
                    InvokeOnUi(delegate
                    {
                        BeginShutdown(true);
                    });
                    break;
                }
            }
        }

        private void InvokeOnUi(MethodInvoker action)
        {
            if (_disposed || _invoker.IsDisposed || !_invoker.IsHandleCreated)
            {
                return;
            }
            try
            {
                _invoker.BeginInvoke(action);
            }
            catch
            {
            }
        }

        private void NotifyUserError(string message, MessageBoxIcon icon)
        {
            AppendLogLine(string.Format("[{0:yyyy-MM-dd HH:mm:ss}] [ERROR] {1}", DateTime.Now, message));
            if (_silentMode)
            {
                ShowBalloon(AppConfig.AppTitle, message.Length > 200 ? message.Substring(0, 200) : message, ToolTipIcon.Warning);
                return;
            }
            MessageBox.Show(message, AppConfig.AppTitle, MessageBoxButtons.OK, icon);
        }

        private void OnNotifyIconMouseClick(object sender, MouseEventArgs e)
        {
            if (e.Button == MouseButtons.Left && !_shuttingDown)
            {
                ProcessHelper.OpenBrowser(AppConfig.PanelUrl);
            }
        }

        private void OnOpenPanelClick(object sender, EventArgs e)
        {
            if (!_shuttingDown)
            {
                ProcessHelper.OpenBrowser(AppConfig.PanelUrl);
            }
        }

        private void OnViewLogClick(object sender, EventArgs e)
        {
            try
            {
                FileInfo fi = new FileInfo(_serverLogPath);
                if (fi.Exists && fi.Length > 0)
                {
                    ProcessHelper.OpenLogFile(_serverLogPath);
                    return;
                }
            }
            catch
            {
            }
            ProcessHelper.OpenLogFile(_launcherLogPath);
        }

        private void OnStopClick(object sender, EventArgs e)
        {
            BeginShutdown(true);
        }

        private void OnRestartClick(object sender, EventArgs e)
        {
            if (_shuttingDown || _restarting)
            {
                return;
            }
            _restarting = true;
            _hasBeenReady = false;
            try
            {
                _readyEvent.Reset();
            }
            catch
            {
            }
            SetTrayState(TrayState.Starting, "Monitor de Precios - Reiniciando...");
            SetMenuEnabled(false);

            Thread restartThread = new Thread(delegate()
            {
                StopServerProcessAndVerifyPort();
                InvokeOnUi(delegate
                {
                    _restarting = false;
                    SetMenuEnabled(true);
                    if (!_shuttingDown)
                    {
                        StartServerAsync(false);
                    }
                });
            });
            restartThread.IsBackground = true;
            restartThread.Start();
        }

        private void OnSessionEnding(object sender, SessionEndingEventArgs e)
        {
            _shuttingDown = true;
            _intentionalStop = true;
            try
            {
                _readyEvent.Reset();
            }
            catch
            {
            }
            try
            {
                _stopEvent.Set();
            }
            catch
            {
            }
            StopServerProcessAndVerifyPort();
            CloseLogWriter();
        }

        private void SetMenuEnabled(bool enabled)
        {
            if (_disposed)
            {
                return;
            }
            _itemRestart.Enabled = enabled;
            _itemStop.Enabled = enabled;
        }

        private void SetTrayState(TrayState state, string tooltip)
        {
            if (_disposed || _notifyIcon == null)
            {
                return;
            }
            if (tooltip != null && tooltip.Length > 63)
            {
                tooltip = tooltip.Substring(0, 63);
            }
            if (state == TrayState.Starting)
            {
                _notifyIcon.Icon = _icons.StartingIcon;
            }
            else if (state == TrayState.Active)
            {
                _notifyIcon.Icon = _icons.ActiveIcon;
            }
            else
            {
                _notifyIcon.Icon = _icons.StoppedIcon;
            }
            _notifyIcon.Text = tooltip;
        }

        private void ShowBalloon(string title, string text, ToolTipIcon icon)
        {
            if (_disposed || _notifyIcon == null || !_notifyIcon.Visible)
            {
                return;
            }
            try
            {
                _notifyIcon.ShowBalloonTip(3000, title, text, icon);
            }
            catch
            {
            }
        }

        private void OpenLogWriter()
        {
            lock (_logLock)
            {
                CloseLogWriterUnlocked();
                _logTail.Clear();
                try
                {
                    string dataDir = Path.GetDirectoryName(_launcherLogPath);
                    if (!string.IsNullOrEmpty(dataDir) && !Directory.Exists(dataDir))
                    {
                        Directory.CreateDirectory(dataDir);
                    }
                    FileInfo fi = new FileInfo(_launcherLogPath);
                    if (fi.Exists && fi.Length > AppConfig.MaxLauncherLogBytes)
                    {
                        string rotated = _launcherLogPath + ".1";
                        if (File.Exists(rotated))
                        {
                            File.Delete(rotated);
                        }
                        File.Move(_launcherLogPath, rotated);
                    }
                    _logStream = new FileStream(_launcherLogPath, FileMode.Append, FileAccess.Write, FileShare.ReadWrite);
                    _logWriter = new StreamWriter(_logStream, new UTF8Encoding(false));
                    _logWriter.AutoFlush = true;
                    _logWriter.WriteLine(string.Format("[{0:yyyy-MM-dd HH:mm:ss}] Iniciando Monitor de Precios...", DateTime.Now));
                    _logWriter.Flush();
                    _logStream.Flush(true);
                }
                catch
                {
                    _logWriter = null;
                    _logStream = null;
                }
            }
        }

        private void AppendLogLine(string line)
        {
            if (line == null)
            {
                return;
            }
            lock (_logLock)
            {
                if (_logTail.Count >= AppConfig.LogRingCapacity)
                {
                    _logTail.Dequeue();
                }
                _logTail.Enqueue(line);
                if (_logWriter != null && _logStream != null)
                {
                    try
                    {
                        _logWriter.WriteLine(line);
                        _logWriter.Flush();
                        _logStream.Flush(true);
                    }
                    catch
                    {
                    }
                }
            }
        }

        private string GetLogTailText()
        {
            lock (_logLock)
            {
                if (_logTail.Count == 0)
                {
                    return "(Sin salida registrada)";
                }
                StringBuilder sb = new StringBuilder();
                foreach (string line in _logTail)
                {
                    sb.AppendLine(line);
                }
                return sb.ToString().TrimEnd();
            }
        }

        private void CloseLogWriter()
        {
            lock (_logLock)
            {
                CloseLogWriterUnlocked();
            }
        }

        private void CloseLogWriterUnlocked()
        {
            if (_logWriter != null)
            {
                try
                {
                    _logWriter.Flush();
                    if (_logStream != null)
                    {
                        _logStream.Flush(true);
                    }
                    _logWriter.Dispose();
                }
                catch
                {
                }
                _logWriter = null;
                _logStream = null;
            }
        }

        private void StartServerAsync(bool openBrowserOnReady)
        {
            int generation;
            string startError = null;
            lock (_procLock)
            {
                _startGeneration++;
                generation = _startGeneration;
                _intentionalStop = false;
                _hasBeenReady = false;
                try
                {
                    _readyEvent.Reset();
                }
                catch
                {
                }

                SetTrayState(TrayState.Starting, "Monitor de Precios - Iniciando...");
                OpenLogWriter();

                string token = ProcessHelper.GenerateShutdownToken();
                _shutdownToken = token;

                ChildProcessJob newJob = new ChildProcessJob();
                _currentJob = newJob;

                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = _pythonExe;
                psi.Arguments = "-m uvicorn app.main:app --host 127.0.0.1 --port " + AppConfig.Port;
                psi.WorkingDirectory = _projectDir;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                psi.StandardOutputEncoding = Encoding.UTF8;
                psi.StandardErrorEncoding = Encoding.UTF8;
                psi.EnvironmentVariables["PYTHONUTF8"] = "1";
                psi.EnvironmentVariables["PYTHONUNBUFFERED"] = "1";
                psi.EnvironmentVariables["MONITOR_SHUTDOWN_TOKEN"] = token;

                try
                {
                    Process proc = new Process();
                    proc.StartInfo = psi;
                    proc.EnableRaisingEvents = true;
                    proc.OutputDataReceived += OnProcessOutput;
                    proc.ErrorDataReceived += OnProcessError;

                    int capturedGen = generation;
                    proc.Exited += delegate(object s, EventArgs args)
                    {
                        OnServerExitedUnexpectedly(capturedGen);
                    };

                    proc.Start();
                    newJob.Attach(proc);
                    proc.BeginOutputReadLine();
                    proc.BeginErrorReadLine();
                    _serverProc = proc;
                }
                catch (Exception ex)
                {
                    startError = ex.Message;
                    _currentJob = null;
                    newJob.Dispose();
                    _serverProc = null;
                }
            }

            if (startError != null)
            {
                CloseLogWriter();
                NotifyUserError("No se pudo iniciar el servidor:\n" + startError, MessageBoxIcon.Error);
                BeginShutdown(false);
                return;
            }

            Thread pollThread = new Thread(delegate()
            {
                PollUntilReady(generation, openBrowserOnReady);
            });
            pollThread.IsBackground = true;
            pollThread.Name = "MonitorHealthPoll";
            pollThread.Start();
        }

        private void OnProcessOutput(object sender, DataReceivedEventArgs e)
        {
            if (e.Data != null)
            {
                AppendLogLine(e.Data);
            }
        }

        private void OnProcessError(object sender, DataReceivedEventArgs e)
        {
            if (e.Data != null)
            {
                AppendLogLine(e.Data);
            }
        }

        private void PollUntilReady(int generation, bool openBrowserOnReady)
        {
            Stopwatch sw = Stopwatch.StartNew();
            while (sw.ElapsedMilliseconds < AppConfig.StartupTimeoutMs)
            {
                if (_shuttingDown || _restarting || generation != _startGeneration)
                {
                    return;
                }

                Process proc;
                lock (_procLock)
                {
                    proc = _serverProc;
                }
                if (proc == null)
                {
                    return;
                }

                try
                {
                    if (proc.HasExited)
                    {
                        int exitCode = proc.ExitCode;
                        InvokeOnUi(delegate
                        {
                            if (_shuttingDown || _restarting || generation != _startGeneration)
                            {
                                return;
                            }
                            string tail = GetLogTailText();
                            NotifyUserError(
                                string.Format("El servidor se cerro al iniciar (codigo {0}).\n\nLog ({1}):\n{2}", exitCode, _launcherLogPath, tail),
                                MessageBoxIcon.Error);
                            BeginShutdown(false);
                        });
                        return;
                    }
                }
                catch
                {
                    return;
                }

                string body = HttpHelper.ProbeHealth();
                if (HttpHelper.LooksLikeHealthResponse(body))
                {
                    InvokeOnUi(delegate
                    {
                        if (_shuttingDown || _restarting || generation != _startGeneration)
                        {
                            return;
                        }
                        _hasBeenReady = true;
                        SetTrayState(TrayState.Active, "Monitor de Precios - Activo (127.0.0.1:8765)");
                        try
                        {
                            _readyEvent.Set();
                        }
                        catch
                        {
                        }
                        AppendLogLine(string.Format("[{0:yyyy-MM-dd HH:mm:ss}] Servidor listo y respondiendo /api/health.", DateTime.Now));
                        if (openBrowserOnReady)
                        {
                            ProcessHelper.OpenBrowser(AppConfig.PanelUrl);
                        }
                        ShowBalloon(
                            "Monitor de Precios activo",
                            "Panel en http://127.0.0.1:8765. Volve a abrir el icono del escritorio para bajarlo.",
                            ToolTipIcon.Info);
                    });
                    return;
                }

                Thread.Sleep(AppConfig.PollIntervalMs);
            }

            InvokeOnUi(delegate
            {
                if (_shuttingDown || _restarting || generation != _startGeneration)
                {
                    return;
                }
                string tail = GetLogTailText();
                NotifyUserError(
                    string.Format("El servidor tardo demasiado en responder en {0}.\n\nLog ({1}):\n{2}", AppConfig.HealthUrl, _launcherLogPath, tail),
                    MessageBoxIcon.Warning);
                BeginShutdown(false);
            });
        }

        private void OnServerExitedUnexpectedly(int generation)
        {
            if (_shuttingDown || _restarting || _intentionalStop || !_hasBeenReady || generation != _startGeneration)
            {
                return;
            }

            bool shouldRestart = false;
            int crashCount = 0;
            lock (_crashLock)
            {
                DateTime now = DateTime.UtcNow;
                DateTime cutoff = now.AddMinutes(-AppConfig.CrashWindowMinutes);
                while (_recentCrashes.Count > 0 && _recentCrashes.Peek() < cutoff)
                {
                    _recentCrashes.Dequeue();
                }
                _recentCrashes.Enqueue(now);
                crashCount = _recentCrashes.Count;
                shouldRestart = crashCount <= AppConfig.MaxAutoRestarts;
            }

            InvokeOnUi(delegate
            {
                if (_shuttingDown || _restarting || _intentionalStop || generation != _startGeneration)
                {
                    return;
                }
                _hasBeenReady = false;
                try
                {
                    _readyEvent.Reset();
                }
                catch
                {
                }

                if (shouldRestart)
                {
                    AppendLogLine(string.Format("[{0:yyyy-MM-dd HH:mm:ss}] [WARN] Servidor caido ({1}/{2}). Reiniciando...", DateTime.Now, crashCount, AppConfig.MaxAutoRestarts));
                    SetTrayState(TrayState.Starting, "Monitor de Precios - Reiniciando...");
                    ShowBalloon(
                        "Monitor de Precios reiniciando",
                        string.Format("El servidor se cerro inesperadamente (intento {0}/{1}).", crashCount, AppConfig.MaxAutoRestarts),
                        ToolTipIcon.Warning);
                    _restarting = true;
                    Thread restartThread = new Thread(delegate()
                    {
                        StopServerProcessAndVerifyPort();
                        Thread.Sleep(1000);
                        InvokeOnUi(delegate
                        {
                            _restarting = false;
                            if (!_shuttingDown)
                            {
                                StartServerAsync(false);
                            }
                        });
                    });
                    restartThread.IsBackground = true;
                    restartThread.Start();
                }
                else
                {
                    SetTrayState(TrayState.Stopped, "Monitor de Precios - Detenido");
                    NotifyUserError(
                        "El servidor se cerro repetidamente. Revisa data\\server.log y data\\launcher.log.",
                        MessageBoxIcon.Error);
                    BeginShutdown(false);
                }
            });
        }

        private void StopServerProcessAndVerifyPort()
        {
            _intentionalStop = true;
            Process proc;
            ChildProcessJob job;
            string token;
            lock (_procLock)
            {
                proc = _serverProc;
                job = _currentJob;
                token = _shutdownToken;
                _serverProc = null;
                _currentJob = null;
                _shutdownToken = null;
            }

            bool exitedCleanly = false;
            if (proc != null)
            {
                try
                {
                    if (!proc.HasExited)
                    {
                        bool sent = HttpHelper.RequestGracefulShutdown(token);
                        if (sent)
                        {
                            AppendLogLine(string.Format("[{0:yyyy-MM-dd HH:mm:ss}] Shutdown ordenado solicitado (/api/internal/shutdown).", DateTime.Now));
                            exitedCleanly = proc.WaitForExit(AppConfig.GracefulShutdownWaitMs);
                            if (exitedCleanly)
                            {
                                ProcessHelper.WaitForPortFree(AppConfig.Port, 1500);
                            }
                        }
                    }
                    else
                    {
                        exitedCleanly = true;
                    }
                }
                catch
                {
                }
            }

            if (job != null)
            {
                try
                {
                    job.Dispose();
                }
                catch
                {
                }
            }

            if (proc != null)
            {
                try
                {
                    proc.CancelOutputRead();
                }
                catch
                {
                }
                try
                {
                    proc.CancelErrorRead();
                }
                catch
                {
                }
                try
                {
                    if (!exitedCleanly && !proc.HasExited)
                    {
                        proc.Kill();
                        proc.WaitForExit(3000);
                    }
                }
                catch
                {
                }
                try
                {
                    proc.Dispose();
                }
                catch
                {
                }
            }

            List<int> remaining = TcpPortHelper.GetListeningPids(AppConfig.Port);
            if (remaining.Count > 0)
            {
                bool looksLikeMonitor = HttpHelper.LooksLikeHealthResponse(HttpHelper.ProbeHealth())
                    || HttpHelper.LooksLikeMonitorResponse(HttpHelper.ProbeServerStatus());
                List<int> toKill = new List<int>();
                for (int i = 0; i < remaining.Count; i++)
                {
                    int pid = remaining[i];
                    if (looksLikeMonitor || ProcessHelper.IsMonitorPythonProcess(pid, _projectDir))
                    {
                        toKill.Add(pid);
                    }
                }
                if (toKill.Count > 0)
                {
                    ProcessHelper.StopPids(toKill);
                    bool free = ProcessHelper.WaitForPortFree(AppConfig.Port, 3000);
                    if (!free)
                    {
                        AppendLogLine(string.Format("[{0:yyyy-MM-dd HH:mm:ss}] [WARN] El puerto {1} sigue ocupado tras detener procesos.", DateTime.Now, AppConfig.Port));
                    }
                }
            }

            CloseLogWriter();
        }

        private void BeginShutdown(bool showToast)
        {
            if (_shuttingDown)
            {
                return;
            }
            _shuttingDown = true;
            _intentionalStop = true;

            try
            {
                _readyEvent.Reset();
            }
            catch
            {
            }
            try
            {
                _stopEvent.Set();
            }
            catch
            {
            }

            SetMenuEnabled(false);
            if (showToast)
            {
                SetTrayState(TrayState.Stopped, "Monitor de Precios - Deteniendo...");
            }

            Thread stopThread = new Thread(delegate()
            {
                StopServerProcessAndVerifyPort();
                InvokeOnUi(delegate
                {
                    if (showToast && !_disposed)
                    {
                        SetTrayState(TrayState.Stopped, "Monitor de Precios - Detenido");
                        ShowBalloon(
                            "Monitor de Precios detenido",
                            "El servidor en el puerto 8765 fue bajado correctamente.",
                            ToolTipIcon.Info);
                        _shutdownTimer.Start();
                    }
                    else
                    {
                        FinalizeAndExit();
                    }
                });
            });
            stopThread.IsBackground = true;
            stopThread.Name = "MonitorShutdownWorker";
            stopThread.Start();
        }

        private void OnShutdownTimerTick(object sender, EventArgs e)
        {
            _shutdownTimer.Stop();
            FinalizeAndExit();
        }

        private void FinalizeAndExit()
        {
            if (_disposed)
            {
                return;
            }
            _disposed = true;
            _shuttingDown = true;

            SystemEvents.SessionEnding -= OnSessionEnding;

            try
            {
                _stopEvent.Set();
            }
            catch
            {
            }
            try
            {
                if (_stopListenerThread != null && _stopListenerThread.IsAlive)
                {
                    _stopListenerThread.Join(1000);
                }
            }
            catch
            {
            }

            try
            {
                _shutdownTimer.Dispose();
            }
            catch
            {
            }

            try
            {
                _notifyIcon.Visible = false;
                _notifyIcon.Dispose();
            }
            catch
            {
            }

            try
            {
                _menu.Dispose();
            }
            catch
            {
            }

            try
            {
                _icons.Dispose();
            }
            catch
            {
            }

            try
            {
                _invoker.Dispose();
            }
            catch
            {
            }

            ExitThread();
        }
    }

    internal static class Program
    {
        private static void ShowStandaloneStoppedToast()
        {
            using (IconFactory icons = new IconFactory())
            using (NotifyIcon ni = new NotifyIcon())
            {
                ni.Icon = icons.StoppedIcon;
                ni.Text = "Monitor de Precios - Detenido";
                ni.Visible = true;
                ni.ShowBalloonTip(
                    2500,
                    "Monitor de Precios detenido",
                    "El servidor en el puerto 8765 fue bajado correctamente.",
                    ToolTipIcon.Info);
                DateTime end = DateTime.UtcNow.AddMilliseconds(AppConfig.ShutdownToastMs);
                while (DateTime.UtcNow < end)
                {
                    Application.DoEvents();
                    Thread.Sleep(50);
                }
                ni.Visible = false;
            }
        }

        private static bool IsMonitorAliveOnPort()
        {
            List<int> listeners = TcpPortHelper.GetListeningPids(AppConfig.Port);
            if (listeners.Count == 0)
            {
                return false;
            }
            string health = HttpHelper.ProbeHealth();
            if (HttpHelper.LooksLikeHealthResponse(health))
            {
                return true;
            }
            string status = HttpHelper.ProbeServerStatus();
            return HttpHelper.LooksLikeMonitorResponse(status);
        }

        [STAThread]
        private static int Main(string[] args)
        {
            bool modeStatus = false;
            bool modeStart = false;
            bool modeStop = false;
            bool noBrowser = false;

            if (args != null)
            {
                for (int i = 0; i < args.Length; i++)
                {
                    string arg = args[i];
                    if (string.Equals(arg, "--status", StringComparison.OrdinalIgnoreCase))
                    {
                        modeStatus = true;
                    }
                    else if (string.Equals(arg, "--start", StringComparison.OrdinalIgnoreCase))
                    {
                        modeStart = true;
                    }
                    else if (string.Equals(arg, "--stop", StringComparison.OrdinalIgnoreCase))
                    {
                        modeStop = true;
                    }
                    else if (string.Equals(arg, "--no-browser", StringComparison.OrdinalIgnoreCase))
                    {
                        noBrowser = true;
                    }
                }
            }

            if (modeStatus)
            {
                return IsMonitorAliveOnPort() ? 0 : 1;
            }

            bool createdNew;
            Mutex mutex = new Mutex(true, AppConfig.MutexName, out createdNew);
            try
            {
                if (!createdNew)
                {
                    if (modeStart)
                    {
                        if (!noBrowser)
                        {
                            ProcessHelper.OpenBrowser(AppConfig.PanelUrl);
                        }
                        return 0;
                    }

                    bool isReady = false;
                    EventWaitHandle existingReady;
                    if (EventWaitHandle.TryOpenExisting(AppConfig.ReadyEventName, out existingReady))
                    {
                        using (existingReady)
                        {
                            isReady = existingReady.WaitOne(0);
                        }
                    }

                    if (!modeStop && !isReady)
                    {
                        return 0;
                    }

                    EventWaitHandle existingStop;
                    if (EventWaitHandle.TryOpenExisting(AppConfig.StopEventName, out existingStop))
                    {
                        using (existingStop)
                        {
                            existingStop.Set();
                        }
                    }
                    return 0;
                }

                // Create Ready/Stop events immediately after acquiring Mutex to close any race window
                bool createdReady;
                bool createdStop;
                using (EventWaitHandle readyEvent = new EventWaitHandle(false, EventResetMode.ManualReset, AppConfig.ReadyEventName, out createdReady))
                using (EventWaitHandle stopEvent = new EventWaitHandle(false, EventResetMode.AutoReset, AppConfig.StopEventName, out createdStop))
                {
                    readyEvent.Reset();
                    stopEvent.Reset();

                    string projectDir = AppConfig.ResolveProjectDir();
                    List<int> listeners = TcpPortHelper.GetListeningPids(AppConfig.Port);
                    if (listeners.Count > 0)
                    {
                        bool looksLikeMonitor = HttpHelper.LooksLikeHealthResponse(HttpHelper.ProbeHealth())
                            || HttpHelper.LooksLikeMonitorResponse(HttpHelper.ProbeServerStatus());
                        bool allVerifiedMonitorPython = true;
                        for (int i = 0; i < listeners.Count; i++)
                        {
                            if (!ProcessHelper.IsMonitorPythonProcess(listeners[i], projectDir))
                            {
                                allVerifiedMonitorPython = false;
                                break;
                            }
                        }

                        if (looksLikeMonitor || allVerifiedMonitorPython)
                        {
                            if (modeStart)
                            {
                                if (!noBrowser)
                                {
                                    ProcessHelper.OpenBrowser(AppConfig.PanelUrl);
                                }
                                return 0;
                            }

                            Application.EnableVisualStyles();
                            Application.SetCompatibleTextRenderingDefault(false);
                            ProcessHelper.StopPids(listeners);
                            ProcessHelper.WaitForPortFree(AppConfig.Port, 3000);
                            if (!noBrowser)
                            {
                                ShowStandaloneStoppedToast();
                            }
                            return 0;
                        }

                        if (!noBrowser)
                        {
                            StringBuilder sb = new StringBuilder();
                            for (int i = 0; i < listeners.Count; i++)
                            {
                                if (i > 0)
                                {
                                    sb.Append(", ");
                                }
                                sb.Append(ProcessHelper.DescribePid(listeners[i]));
                            }
                            MessageBox.Show(
                                string.Format("El puerto {0} esta ocupado por otro proceso:\n{1}", AppConfig.Port, sb.ToString()),
                                AppConfig.AppTitle,
                                MessageBoxButtons.OK,
                                MessageBoxIcon.Warning);
                        }
                        return 1;
                    }

                    if (modeStop)
                    {
                        return 0;
                    }

                    if (string.IsNullOrEmpty(projectDir))
                    {
                        if (!noBrowser)
                        {
                            MessageBox.Show(
                                "No se encontro la carpeta del proyecto Monitor de Precios ni su entorno virtual (.venv\\Scripts\\python.exe).\n\nRuta esperada:\n" + AppConfig.DefaultProjectDir,
                                AppConfig.AppTitle,
                                MessageBoxButtons.OK,
                                MessageBoxIcon.Error);
                        }
                        return 1;
                    }

                    Application.EnableVisualStyles();
                    Application.SetCompatibleTextRenderingDefault(false);
                    using (MonitorAppContext context = new MonitorAppContext(projectDir, !noBrowser, noBrowser, readyEvent, stopEvent))
                    {
                        Application.Run(context);
                    }
                    return 0;
                }
            }
            finally
            {
                try
                {
                    if (createdNew)
                    {
                        mutex.ReleaseMutex();
                    }
                }
                catch
                {
                }
                mutex.Dispose();
            }
        }
    }
}
