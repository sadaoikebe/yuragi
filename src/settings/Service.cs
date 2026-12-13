// The window's work is done in Python (yuragi/ime/admin_service.py), started from engine.json
// like the engine: one request line, one reply line, in order.
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;

namespace Yuragi.Settings;

// What the Python side answers with.
public record Outcome(bool Ok, string Message, string? Key = null);
public record Word(string Reading, string Surface, string Pos, int Cost)
{
    public string CostText => Cost.ToString();
}
public record Learned(string Reading, string Surface, string When, bool Word)
{
    public string Mark => Word ? "○" : "";
}
public record Setting(string Name, string Label, string Help, string Value, string[] Choices, bool Slider)
{
    public bool Picker => !Slider;
    public double Last => Choices.Length - 1;
    public double Step => System.Array.IndexOf(Choices, Value);  // the slider's place: the choices are a range's steps
}
public record State(Word[] Words, Learned[] Learned, string Counts, Setting[] Settings, string[] Pos, int DefaultCost);
public record Status(string Engine, string[][] Rows);
public record KeyRow(string Key, string Label, string[] Cells);
public record KeyTable(string Keyboard, string[] Presets, int Selected, bool Custom, string Name, string[] Notes, string[] Phases,
                       KeyRow[] Rows);
public record PhaseChoice(string Id, string Label, bool Allowed, string Picked, string Now, string[] Choices);
public record KeyDetail(string Key, PhaseChoice[] Phases);

public sealed class Service(string engineJson)
{
    public static readonly JsonSerializerOptions Json = new() { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower };
    /// The installed version's tag: engine.json is in versions/<tag>/ (DESIGN「置き場所」).
    public string Version { get; } = Path.GetFileName(Path.GetDirectoryName(Path.GetFullPath(engineJson))) ?? "";
    private readonly SemaphoreSlim turn = new(1);
    private Process? python;

    /// The reply to one request, or null when the Python side cannot be started or went away.
    /// The next call starts it again.
    public async Task<JsonNode?> Call(string op, params (string Name, object Value)[] args)
    {
        var request = new JsonObject { ["op"] = op };
        foreach (var (name, value) in args) request[name] = JsonSerializer.SerializeToNode(value);
        await turn.WaitAsync();
        try
        {
            python ??= Start();
            await python.StandardInput.WriteLineAsync(request.ToJsonString());
            await python.StandardInput.FlushAsync();
            if (await python.StandardOutput.ReadLineAsync() is string line) return JsonNode.Parse(line);
        }
        catch (Exception)  // engine.json cannot be used, Python cannot be started or has gone
        {
        }
        finally
        {
            turn.Release();
        }
        python?.Dispose();
        python = null;
        return null;
    }

    private Process Start()
    {
        var engine = JsonNode.Parse(File.ReadAllText(engineJson))!;
        var start = new ProcessStartInfo(engine["python"]!.GetValue<string>())
        {
            WorkingDirectory = engine["app"]!.GetValue<string>(),
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            CreateNoWindow = true,
            StandardInputEncoding = new UTF8Encoding(false),
            StandardOutputEncoding = Encoding.UTF8,
        };
        foreach (var arg in engine["admin_args"]!.AsArray()) start.ArgumentList.Add(arg!.GetValue<string>());
        return Process.Start(start)!;
    }
}
