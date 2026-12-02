using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Ports;
using System.Linq;
using System.Net;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

sealed class Bridge
{
    public volatile string Selection;
    public volatile string Status = "UART 및 대시보드 연결 대기";
    public volatile bool Ready;
    public volatile string LastGoodPort;
    readonly string token;
    readonly Thread worker;
    readonly ManualResetEvent stopped = new ManualResetEvent(false);
    readonly JavaScriptSerializer json = new JavaScriptSerializer();
    readonly Action<string> log;

    public Bridge(string token, string selection, string lastGoodPort, Action<string> log)
    {
        this.token = token;
        Selection = selection;
        LastGoodPort = lastGoodPort;
        this.log = log;
        worker = new Thread(Run) { IsBackground = true };
        worker.Start();
    }

    public void Stop()
    {
        stopped.Set();
        if (worker.Join(3500)) stopped.Dispose();
    }

    void Run()
    {
        while (!stopped.WaitOne(0))
        {
            string selection = Selection;
            string[] ports = SerialPort.GetPortNames().OrderBy(name => name).ToArray();
            var candidates = selection == "auto"
                ? new[] { LastGoodPort, "COM7" }.Concat(ports).Where(port => !String.IsNullOrEmpty(port))
                    .Distinct(StringComparer.OrdinalIgnoreCase)
                : new[] { selection };
            foreach (string candidate in candidates)
            {
                if (stopped.WaitOne(0) || selection != Selection) break;
                try
                {
                    log("UART probe: " + candidate);
                    if (Connect(candidate, ports, selection)) break;
                }
                catch (Exception ex)
                {
                    if (!(ex is IOException || ex is InvalidOperationException ||
                          ex is UnauthorizedAccessException || ex is TimeoutException)) throw;
                    Exchange(null, ports, null, candidate + ": " + ex.Message);
                }
            }
            if (!stopped.WaitOne(0)) Exchange(null, ports, null, null);
            stopped.WaitOne(600);
        }
    }

    bool Connect(string candidate, string[] ports, string selection)
    {
        using (var serial = new SerialPort(candidate, 115200, Parity.None, 8, StopBits.One))
        {
            serial.Encoding = Encoding.UTF8;
            serial.WriteTimeout = 400;
            serial.Open();
            var buffer = new StringBuilder();
            bool recognized = false;
            string phase = "WAIT";
            DateTime last = DateTime.UtcNow;
            serial.Write("?");
            DateTime nextProbe = last.AddSeconds(1.4);
            var lines = new List<string>();
            while (!stopped.WaitOne(100) && selection == Selection)
            {
                DateTime now = DateTime.UtcNow;
                buffer.Append(serial.ReadExisting());
                if (buffer.Length > 16384) buffer.Clear();
                string available = buffer.ToString();
                int offset = 0, newline;
                while ((newline = available.IndexOf('\n', offset)) >= 0)
                {
                    string line = available.Substring(offset, newline - offset).TrimEnd('\r');
                    offset = newline + 1;
                    if (!line.StartsWith("@MK3 ", StringComparison.Ordinal)) continue;
                    string kind = line.Substring(5).Split(' ')[0];
                    if (kind == "BOOT" || kind == "LOADING" || kind == "READY" || kind == "RECORDING" ||
                        kind == "BUSY" || kind == "FATAL") phase = kind;
                    if (kind == "READY" && !String.Equals(candidate, LastGoodPort, StringComparison.OrdinalIgnoreCase))
                    {
                        LastGoodPort = candidate;
                        log("UART ready: " + candidate);
                    }
                    recognized = true;
                    last = now;
                    lines.Add(line);
                }
                if (offset > 0) buffer.Remove(0, offset);
                double timeout = !recognized ? 2 : phase == "LOADING" || phase == "BUSY" ? 150 : 8;
                if (phase != "FATAL" && (now - last).TotalSeconds > timeout) return recognized;
                if (recognized)
                {
                    string command = Exchange(candidate, ports, lines, null);
                    if (command != null)
                    {
                        serial.Write(command);
                        nextProbe = now.AddSeconds(2);
                    }
                }
                if (now >= nextProbe && phase != "BUSY" && phase != "LOADING" && phase != "FATAL")
                {
                    serial.Write("?");
                    nextProbe = now.AddSeconds(1.4);
                }
            }
            if (phase == "RECORDING") serial.Write("E");
            return recognized;
        }
    }

    static bool IsSettled(string service)
    {
        return service != "확인 중" && service != "시작 중";
    }

    string Exchange(string port, string[] ports, List<string> lines, string error)
    {
        var data = new { port = port, ports = ports, lines = lines ?? new List<string>(), error = error };
        try
        {
            string body = Launcher.Send("/bridge", token, json.Serialize(data), 900);
            if (lines != null) lines.Clear();
            var response = json.Deserialize<Dictionary<string, object>>(body);
            string llm = (string)response["llm"], api = (string)response["api"];
            string correctionLlm = (string)response["correction_llm"];
            string correctionApi = (string)response["correction_api"];
            Ready = IsSettled(llm) && IsSettled(api) && IsSettled(correctionLlm) && IsSettled(correctionApi);
            Status = "LLM · " + llm + Environment.NewLine + "FastAPI · " + api + Environment.NewLine +
                "교정 LLM · " + correctionLlm + Environment.NewLine + "교정 API · " + correctionApi + Environment.NewLine +
                "UART · " + (error ?? port ?? "MK3 탐색 중");
            return response["command"] as string;
        }
        catch (WebException)
        {
            Ready = false;
            Status = "WSL 대시보드 연결 대기";
            if (lines != null && lines.Count > 100) lines.Clear();
            return null;
        }
    }
}
