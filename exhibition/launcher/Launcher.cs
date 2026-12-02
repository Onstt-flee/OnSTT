using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Ports;
using System.Linq;
using System.Net;
using System.Text;
using System.Threading;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using System.Windows.Forms;

sealed class Launcher : Form
{
    const string Address = "http://127.0.0.1:8765";
    readonly string root = AppDomain.CurrentDomain.BaseDirectory;
    readonly JavaScriptSerializer json = new JavaScriptSerializer();
    readonly ComboBox ports = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Width = 95 };
    readonly Label status = new Label { AutoSize = true, MaximumSize = new System.Drawing.Size(535, 0) };
    readonly System.Windows.Forms.Timer monitor = new System.Windows.Forms.Timer { Interval = 700 };
    Dictionary<string, object> config;
    Process server;
    Bridge bridge;
    string token;
    bool openAfterReady, restarting;

    [STAThread]
    static void Main()
    {
        bool created;
        using (var mutex = new Mutex(true, @"Local\ONSTT_Exhibition_Launcher", out created))
        {
            if (!created) { MessageBox.Show("ONSTT가 이미 실행 중입니다."); return; }
            Application.EnableVisualStyles();
            Application.Run(new Launcher());
        }
    }

    Launcher()
    {
        Text = "ONSTT · 전시 런처";
        ClientSize = new System.Drawing.Size(560, 200);
        string path = Path.Combine(root, "config.json");
        try
        {
            config = json.Deserialize<Dictionary<string, object>>(File.ReadAllText(path));
            if (!File.Exists(Path.Combine(root, "server.py"))) throw new FileNotFoundException("server.py");
        }
        catch (Exception ex)
        {
            MessageBox.Show(ex.Message, "ONSTT 설정 확인");
            Shown += delegate { Close(); };
            return;
        }
        var layout = new FlowLayoutPanel { Dock = DockStyle.Fill, Padding = new Padding(12), AutoScroll = true };
        Controls.Add(layout);
        layout.Controls.Add(new Label { Text = "UART 포트", AutoSize = true, Margin = new Padding(0, 8, 8, 0) });
        layout.Controls.Add(ports);
        AddButton(layout, "대시보드", delegate { Open(Address); });
        AddButton(layout, "로그", delegate { Open(Path.Combine(root, "logs")); });
        AddButton(layout, "재시작", delegate { Restart(); });
        AddButton(layout, "종료", delegate { Close(); });
        layout.SetFlowBreak(layout.Controls[layout.Controls.Count - 1], true);
        layout.Controls.Add(status);
        Directory.CreateDirectory(Path.Combine(root, "logs"));
        UpdatePorts(Setting("com_port"));
        ports.DropDown += delegate { UpdatePorts(Convert.ToString(ports.SelectedItem)); };
        ports.SelectionChangeCommitted += delegate {
            var selected = Convert.ToString(ports.SelectedItem);
            if (bridge != null) bridge.Selection = selected;
            config["com_port"] = selected;
            try { File.WriteAllText(path, json.Serialize(config), new UTF8Encoding(false)); }
            catch (IOException ex) { MessageBox.Show(ex.Message, "COM 설정 저장"); }
        };
        monitor.Tick += delegate { Poll(); };
        FormClosing += delegate { monitor.Stop(); StopSystem(); };
        Shown += delegate { StartSystem(); };
    }

    void UpdatePorts(string selection)
    {
        if (String.IsNullOrEmpty(selection)) selection = "auto";
        ports.Items.Clear();
        ports.Items.Add("auto");
        foreach (string port in SerialPort.GetPortNames().OrderBy(value => value)) ports.Items.Add(port);
        if (!ports.Items.Contains(selection)) ports.Items.Add(selection);
        ports.SelectedItem = selection;
    }

    string Setting(string key)
    {
        object value;
        return config.TryGetValue(key, out value) ? Convert.ToString(value) : "";
    }

    void SaveLastPort()
    {
        if (bridge == null) return;
        string port = bridge.LastGoodPort;
        if (String.IsNullOrEmpty(port) || port == Setting("last_good_port")) return;
        string previous = Setting("last_good_port");
        config["last_good_port"] = port;
        try
        {
            File.WriteAllText(Path.Combine(root, "config.json"), json.Serialize(config), new UTF8Encoding(false));
        }
        catch (IOException)
        {
            config["last_good_port"] = previous;
        }
    }

    static void AddButton(Control target, string label, Action action)
    {
        var button = new Button { Text = label, AutoSize = true };
        button.Click += delegate { action(); };
        target.Controls.Add(button);
    }

    static void Open(string target)
    {
        try { Process.Start(target); }
        catch (Exception ex) { MessageBox.Show(ex.Message); }
    }

    void StartSystem()
    {
        try
        {
            token = Guid.NewGuid().ToString("N");
            string directory = root.TrimEnd('\\');
            if (directory.Length < 3 || directory[1] != ':')
                throw new InvalidOperationException("Windows 로컬 드라이브에서 런처를 실행해 주세요.");
            string linux = "/mnt/" + Char.ToLowerInvariant(directory[0]) + directory.Substring(2).Replace('\\', '/');
            string distro = Setting("wsl_distribution");
            if (!Regex.IsMatch(distro, @"^[A-Za-z0-9._-]*$"))
                throw new ArgumentException("WSL 배포판 이름을 확인해 주세요.");
            string args = String.IsNullOrEmpty(distro) ? "" : "--distribution " + distro + " ";
            args += "--exec /usr/bin/python3 \"" + linux + "/server.py\" --token " + token;
            string log = Path.Combine(root, "logs", "launcher.log");
            string wsl = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "wsl.exe");
            var info = new ProcessStartInfo(wsl, args) {
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
            };
            info.EnvironmentVariables["WSL_UTF8"] = "1";
            server = new Process { StartInfo = info };
            Action<string> appendLog = delegate(string line) {
                if (line != null) lock (this) {
                    try { File.AppendAllText(log, line + Environment.NewLine); }
                    catch (IOException) { }
                }
            };
            DataReceivedEventHandler append = delegate(object sender, DataReceivedEventArgs e) { appendLog(e.Data); };
            server.OutputDataReceived += append;
            server.ErrorDataReceived += append;
            server.Start();
            server.BeginOutputReadLine();
            server.BeginErrorReadLine();
            bridge = new Bridge(token, Convert.ToString(ports.SelectedItem), Setting("last_good_port"), appendLog);
            status.Text = "WSL 및 서비스 시작 중";
            openAfterReady = true;
            monitor.Start();
        }
        catch (Exception ex) { status.Text = ex.Message; }
    }

    void Poll()
    {
        if (server == null || server.HasExited)
        {
            status.Text = "시작 실패 · logs/launcher.log";
            monitor.Stop();
            return;
        }
        // Bridge requests already run independently of the UI thread.
        SaveLastPort();
        string message = bridge.Status;
        status.Text = message;
        if (openAfterReady && bridge.Ready)
        {
            Open(Address);
            openAfterReady = false;
        }
    }

    void Restart()
    {
        if (restarting) return;
        restarting = true;
        monitor.Stop();
        StopSystem();
        StartSystem();
        restarting = false;
    }

    void StopSystem()
    {
        SaveLastPort();
        if (bridge != null) { bridge.Stop(); bridge = null; }
        if (server == null) return;
        if (!server.HasExited)
        {
            try { Send("/shutdown", token, "{}", 2500); }
            catch (WebException) { }
            if (!server.WaitForExit(20000)) server.Kill();
        }
        server.Dispose();
        server = null;
    }

    internal static string Send(string route, string token, string payload, int timeout)
    {
        var request = (HttpWebRequest)WebRequest.Create(Address + route);
        request.Proxy = null;
        request.Timeout = timeout;
        request.ReadWriteTimeout = timeout;
        request.Method = "POST";
        request.ContentType = "application/json";
        request.Headers["X-ONSTT-Bridge"] = token;
        byte[] bytes = Encoding.UTF8.GetBytes(payload);
        request.ContentLength = bytes.Length;
        using (var output = request.GetRequestStream()) output.Write(bytes, 0, bytes.Length);
        using (var response = request.GetResponse())
        using (var input = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
            return input.ReadToEnd();
    }
}
