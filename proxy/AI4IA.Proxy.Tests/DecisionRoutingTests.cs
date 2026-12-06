using System.Diagnostics;
using System.Text;
using System.Xml;
using System.Xml.Linq;
using Newtonsoft.Json.Linq;

namespace AI4IA.Proxy.Tests;

[TestClass]
[DoNotParallelize]
public sealed class DecisionRoutingTests
{
    // The retired Microsoft-Decision-1 row is gone from infra/models.json, so the
    // committed catalog has no Decision route. The real generator renders one
    // synthetic Decision row; only its input catalog is synthetic.
    private const string Retired = "decision-1-slurmfactory-eastus2-dz";
    private static readonly Lazy<(IReadOnlyDictionary<string, XElement> Catalog, string Deployment,
        Func<string, ApimContext, object> Evaluate)> Synthetic = new(Generate);

    private static string Deployment() => Synthetic.Value.Deployment;

    private static ApimPolicyHarness Policy(WireServer provider, string operation = "systemone", string method = "POST",
        bool committed = false)
    {
        string deployment = committed ? Retired : Deployment();
        var policy = new ApimPolicyHarness(new WireRequest(
            $"/openai/deployments/{deployment}/{operation}?api-version=caller&tracking=caller",
            "HTTP/1.1",
            new(StringComparer.OrdinalIgnoreCase)
            {
                ["x-LLMModel"] = deployment, ["api-key"] = "caller-secret",
                ["Authorization"] = "Bearer caller-token",
            },
            Encoding.UTF8.GetBytes("""{"model":"caller-model","state":"synthetic","questions":{"q":{"type":"noul","instructions":"Is this synthetic?"},"team":{"type":"choice","instructions":"Choose a team.","criteria":{"design":"Visual","engineering":"Crashes"}},"severity":{"type":"score","instructions":"Rate severity.","criteria":["Minor","Major"]}}}"""),
            Method: method), provider)
        {
            UseCatalog = true,
        };
        if (!committed)
        {
            policy.GeneratedCatalog = Synthetic.Value.Catalog;
            policy.ExpressionEvaluator = Synthetic.Value.Evaluate;
        }
        var regions = committed
            ? CommittedCatalog()["models"]!.SelectMany(m => m["options"]!).Select(o => o.Value<string>("region")!).Distinct()
            : ["eastus2"];
        foreach (string region in regions)
        {
            policy.Context.NamedValues[$"foundry-{region}-endpoint"] = "https://unused.invalid";
            policy.Context.NamedValues[$"foundry-{region}-services-endpoint"] = provider.Url;
        }
        policy.Context.NamedValues["claude-target-endpoint"] = "https://unused-claude.invalid";
        return policy;
    }

    private static string Root()
    {
        for (var directory = new DirectoryInfo(AppContext.BaseDirectory); directory is not null; directory = directory.Parent)
            if (File.Exists(Path.Combine(directory.FullName, "scripts", "gen-gateway-policy.py")))
                return directory.FullName;
        throw new AssertFailedException("Repository generator source must be present.");
    }

    private static XElement ParseXml(string text)
    {
        using var reader = new XmlTextReader(new StringReader(text))
        {
            Normalization = false, DtdProcessing = DtdProcessing.Prohibit, XmlResolver = null,
        };
        return XElement.Load(reader);
    }

    private static JObject CommittedCatalog() => JObject.Parse(File.ReadAllText(
        Path.Combine(Root(), "app", "api", "src", "ai4ia_api", "data", "model_catalog.json")));

    private static (IReadOnlyDictionary<string, XElement>, string, Func<string, ApimContext, object>) Generate()
    {
        const string script = """
            import importlib.util, json, sys
            from pathlib import Path
            from tempfile import TemporaryDirectory
            path = Path(sys.argv[1]) / "scripts" / "gen-gateway-policy.py"
            spec = importlib.util.spec_from_file_location("decision_fixture", path)
            gen = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(gen)
            decision = {"name": "Synthetic-Decision", "deploymentNameBase": "fixture-decision",
                "format": "Microsoft", "category": "decision", "api": "decision",
                "deployments": [{"region": "eastus2", "sku": "DataZoneStandard", "version": "1", "capacity": 1}]}
            models = {
                "naming": {"subscriptionToken": "fixture", "skuShort": {"DataZoneStandard": "dz"}},
                "regions": {"eastus2": {"dataZone": "US"}},
                "catalog": [decision],
            }
            with TemporaryDirectory(prefix="ai4ia-decision-routing-") as tmp:
                gen.MODELS_PATH = Path(tmp) / "models.json"
                gen.MODELS_PATH.write_text(json.dumps(models), encoding="utf-8")
                setup, catalog = gen.generate_endpoint_policies()
                fragments = dict(zip(gen.CATALOG_FRAGMENT_IDS, catalog))
                fragments[gen.SETUP_FRAGMENT_ID] = setup
                print(json.dumps({"fragments": fragments, "deployment": gen.deployment_name(
                    model=gen.deployment_base(decision), subscription_token="fixture", region="eastus2",
                    sku="DataZoneStandard", sku_short=models["naming"]["skuShort"])}))
            """;
        var start = new ProcessStartInfo("python")
        {
            RedirectStandardOutput = true, RedirectStandardError = true, UseShellExecute = false,
        };
        start.ArgumentList.Add("-c");
        start.ArgumentList.Add(script);
        start.ArgumentList.Add(Root());
        using var process = Process.Start(start)!;
        var stdout = process.StandardOutput.ReadToEndAsync();
        var stderr = process.StandardError.ReadToEndAsync();
        if (!process.WaitForExit(TimeSpan.FromSeconds(30)))
        {
            process.Kill(entireProcessTree: true);
            throw new AssertFailedException("Offline Decision policy generation timed out.");
        }
        Assert.AreEqual(0, process.ExitCode, stderr.Result);
        string output = stdout.Result;
        Assert.IsTrue(output.Length < 512 * 1024, "Fixture output exceeds the bound.");
        var raw = JObject.Parse(output);
        var catalog = ((JObject)raw["fragments"]!).Properties().ToDictionary(
            prop => prop.Name, prop => ParseXml(prop.Value.Value<string>()!));
        return (catalog, raw.Value<string>("deployment")!, ApimPolicyHarness.CompilePolicies(catalog.Values));
    }

    [ClassInitialize]
    public static void Initialize(TestContext context)
    {
        ApimPolicyHarness.CompileBeforeTimedRequests();
        _ = Synthetic.Value;
    }

    [DataTestMethod]
    [DataRow(200, false)]
    [DataRow(200, true)]
    [DataRow(429, false)]
    [DataRow(503, false)]
    public async Task NativeDecisionUsesExactRouteAndNeverRequestsReplay(int status, bool eof)
    {
        byte[] native = """{"model":"microsoft-decision-1","answers":{"q":{"type":"noul","noul":0.75},"team":{"type":"choice","choice":"design","probabilities":{"design":0.8,"engineering":0.2}},"severity":{"type":"score","score":0.3,"confidence":0.9,"probabilities":{"0":0.7,"1":0.3}}},"usage":{"input_tokens":10,"output_tokens":1}}"""u8.ToArray();
        await using var provider = new WireServer(_ => Task.FromResult(new WireReply(
            status, RawBody: native, EofDelimited: eof,
            Headers: new Dictionary<string, string[]>(StringComparer.OrdinalIgnoreCase)
            {
                ["Content-Type"] = ["application/json"],
                ["TOKENPROCESSOR"] = ["untrusted"], ["S7PREQUEUE"] = ["true"],
            })));
        var policy = Policy(provider);
        await policy.Run();
        Assert.AreEqual(status, policy.Context.Response.StatusCode);
        Assert.AreEqual(1, policy.Sends);
        var sent = provider.Requests.Single();
        Assert.AreEqual("/providers/microsoft/v1/systemone", sent.Path);
        Assert.AreEqual(Deployment(), JObject.Parse(Encoding.UTF8.GetString(sent.Body)).Value<string>("model"));
        Assert.IsFalse(sent.Headers.ContainsKey("api-key"));
        Assert.AreNotEqual("Bearer caller-token", sent.Headers["Authorization"]);
        Assert.AreEqual(("https://cognitiveservices.azure.com", (string?)null), policy.Identities.Single());
        Assert.IsFalse(policy.Context.Response.Headers.ContainsKey("TOKENPROCESSOR"));
        Assert.IsFalse(policy.Context.Response.Headers.ContainsKey("S7PREQUEUE"));
        CollectionAssert.AreEqual(native, policy.Context.Response.Body.Bytes);
    }

    [DataTestMethod]
    [DataRow("chat/completions", "POST")]
    [DataRow("systemone/extra", "POST")]
    [DataRow("systemone/", "POST")]
    [DataRow("systemone", "GET")]
    public async Task OtherOperationsAreRefusedBeforeAnyProviderSend(string operation, string method)
    {
        await using var provider = new WireServer(_ => Task.FromResult(new WireReply(200)));
        var invalid = Policy(provider, operation, method);
        await invalid.Run();
        Assert.AreEqual(404, invalid.Context.Response.StatusCode);
        Assert.AreEqual(0, provider.Requests.Count);
        var valid = Policy(provider);
        await valid.Run();
        Assert.AreEqual(1, provider.Requests.Count);
    }

    [TestMethod]
    public async Task RetiredDecisionHasNoCommittedRouteWhileSyntheticRowStillRoutes()
    {
        Assert.IsFalse(CommittedCatalog()["models"]!.Any(m => m.Value<string>("category") == "decision"));
        await using var provider = new WireServer(_ => Task.FromResult(new WireReply(200)));
        var retired = Policy(provider, committed: true);
        await retired.Run();
        Assert.AreEqual(404, retired.Context.Response.StatusCode);
        Assert.AreEqual(0, retired.Sends);
        Assert.AreEqual(0, provider.Requests.Count);
        var control = Policy(provider);
        await control.Run();
        Assert.AreEqual(200, control.Context.Response.StatusCode);
        Assert.AreEqual(1, provider.Requests.Count);
    }
}
