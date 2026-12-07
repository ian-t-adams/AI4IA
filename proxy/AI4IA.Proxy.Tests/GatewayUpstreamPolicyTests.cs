using System.Text.RegularExpressions;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging.Abstractions;
using Microsoft.Extensions.Options;
using SimpleL7Proxy.Auth;
using SimpleL7Proxy.Backend;
using SimpleL7Proxy.Config;

namespace AI4IA.Proxy.Tests;

/// <summary>
/// Binds the last authored AI4IA proxy settings to the vendored parser, host configuration and
/// circuit breaker, so a pin refresh that changes their meaning fails here. The hosted proxy and
/// its gateway.bicep are retired; <see cref="GatewaySource"/> freezes their final authored values.
/// </summary>
[TestClass]
[DoNotParallelize] // HostConfig keeps its service provider in static state.
public sealed class GatewayUpstreamPolicyTests
{
    private const string LoopbackGateway = "http://127.0.0.1:9";

    [TestMethod]
    public void AuthoredDisallowedHeadersParseToEveryUpstreamCallerControl()
    {
        // The behavioral controls, the header surviving to the worker without this policy,
        // run through the real listener and worker in IngressWorkerPolicyTests.
        var configured = AuthoredDisallowedHeaders();
        foreach (string header in new[] { "S7P-Model-Override", "S7PDEBUGBODY", "S7PDEBUGSTREAM" })
            Assert.IsTrue(configured.Contains(header, StringComparer.OrdinalIgnoreCase), header);
    }

    /// <summary>The authored gateway.bicep DisallowedHeaders, as the proxy's parser reads them.</summary>
    internal static List<string> AuthoredDisallowedHeaders()
    {
        var match = Regex.Match(GatewaySource(),
            @"name:\s*'DisallowedHeaders'\s+value:\s*string\(\[(?<items>[^\]]*)\]\)");
        Assert.IsTrue(match.Success, "gateway.bicep must author DisallowedHeaders for the proxy");
        var authored = Regex.Matches(match.Groups["items"].Value, "'([^']+)'")
            .Select(item => item.Groups[1].Value).ToArray();
        // Bicep's string([...]) renders a JSON array, which is what the proxy receives.
        string rendered = "[" + string.Join(",", authored.Select(item => $"\"{item}\"")) + "]";
        return ConfigParser.ApplyEnv(new() { ["DisallowedHeaders"] = rendered }, new ProxyConfig()).DisallowedHeaders;
    }

    [DataTestMethod]
    [DataRow("Host1")]
    [DataRow("Host2")]
    public void AuthoredHostsDoNotLetOneRetryAfterBlockTheGateway(string name)
    {
        string authored = AuthoredHosts()[name];
        StringAssert.Contains(authored, ";retryafter=false");
        using var services = Services();
        HostConfig.Initialize(NullLogger.Instance, services);
        foreach (bool upstreamDefault in new[] { false, true })
        {
            // The control flips only this flag back to the upstream default.
            var config = new HostConfig(upstreamDefault
                ? authored.Replace(";retryafter=false", ";retryafter=true", StringComparison.Ordinal)
                : authored);
            try
            {
                config.Activate();
                Assert.AreEqual(upstreamDefault, config.UsesRetryAfter);
                using var response = new HttpResponseMessage(System.Net.HttpStatusCode.ServiceUnavailable);
                response.Headers.TryAddWithoutValidation("retry-after-ms", "30000");
                config.TrackStatus(503, true, "fixture", response.Headers);
                // One 5xx carrying APIM's retry-after-ms must not block the only catch-all host.
                Assert.AreEqual(upstreamDefault, config.GetMsToNextRetry() > 0);
            }
            finally
            {
                config.SpinDown();
            }
        }
    }

    [TestMethod]
    public void AuthoredMaxAttemptsReachesTheMultiPassBudget()
    {
        Assert.AreEqual(1, AuthoredMaxAttempts());
        // Control: upstream's default MultiPass budget is larger, so the authored value matters.
        Assert.AreEqual(10, new ProxyConfig().MaxAttempts);
    }

    internal static int AuthoredMaxAttempts()
    {
        var match = Regex.Match(GatewaySource(), @"\{\s*name:\s*'MaxAttempts',\s*value:\s*'(?<value>[^']+)'\s*\}");
        Assert.IsTrue(match.Success, "gateway.bicep must author MaxAttempts for the proxy");
        return ConfigParser.ApplyEnv(new() { ["MaxAttempts"] = match.Groups["value"].Value }, new ProxyConfig()).MaxAttempts;
    }

    internal static Dictionary<string, string> AuthoredHosts()
    {
        var matches = Regex.Matches(GatewaySource(), @"name:\s*'(Host[12])'\s+value:\s*'([^']+)'");
        Assert.AreEqual(2, matches.Count);
        return matches.ToDictionary(
            match => match.Groups[1].Value,
            match => match.Groups[2].Value.Replace("${sharedApimGatewayUrl}", LoopbackGateway));
    }

    /// <summary>An authored gateway.bicep proxy setting whose value is a string literal.</summary>
    internal static string AuthoredLiteral(string name)
    {
        var match = Regex.Match(GatewaySource(),
            @"\{\s*name:\s*'" + Regex.Escape(name) + @"',\s*value:\s*'(?<value>[^']*)'\s*\}");
        Assert.IsTrue(match.Success, $"gateway.bicep must author {name} for the proxy");
        return match.Groups["value"].Value;
    }

    /// <summary>An authored gateway.bicep string list, rendered the way Bicep's string([...]) does.</summary>
    internal static string AuthoredList(string name)
    {
        var match = Regex.Match(GatewaySource(),
            @"name:\s*'" + Regex.Escape(name) + @"'\s+value:\s*string\(\[(?<items>[^\]]*)\]\)");
        Assert.IsTrue(match.Success, $"gateway.bicep must author {name} for the proxy");
        var items = Regex.Matches(match.Groups["items"].Value, "'([^']+)'").Select(item => $"\"{item.Groups[1].Value}\"");
        return "[" + string.Join(",", items) + "]";
    }

    private static ServiceProvider Services()
    {
        var options = Options.Create(new ProxyConfig());
        var services = new ServiceCollection();
        services.AddSingleton<IOptions<ProxyConfig>>(options);
        services.AddTransient<ICircuitBreaker>(_ => new CircuitBreaker(options, NullLogger<CircuitBreaker>.Instance));
        services.AddSingleton<IBackendTokenProvider, AzureProvider>();
        return services.BuildServiceProvider();
    }

    // Verbatim excerpt of the retired infra/modules/gateway.bicep proxy environment.
    internal static string GatewaySource() => """
          {
            name: 'Host1'
            value: 'host=${sharedApimGatewayUrl};mode=apim;probe=/openai/status;processor=OpenAI;api-key-header=Ocp-Apim-Subscription-Key;retryafter=false'
          }
          {
            name: 'Host2'
            value: 'host=${sharedApimGatewayUrl};path=/ai4ia-attempts-v1;stripprefix=false;mode=apim;probe=/;processor=OpenAI;api-key-header=Ocp-Apim-Subscription-Key;retryafter=false'
          }
          { name: 'MaxAttempts', value: '1' }
          { name: 'ValidateAuthConfig', value: 'enabled=true;mode=key;header=S7P-KEY' }
          {
            name: 'StripRequestHeaders'
            value: string([
              'Authorization'
              'S7P-KEY'
              'X-AI4IA-App-Id'
              'X-AI4IA-User-Id'
              'X-UserProfile'
            ])
          }
          {
            name: 'DisallowedHeaders'
            value: string([
              'S7P-Model-Override'
              'S7PDEBUGBODY'
              'S7PDEBUGSTREAM'
            ])
          }
          { name: 'LogAllRequestHeaders', value: 'false' }
        """;

    // HostConfig resolves its token provider by type name; the authored hosts use API keys only.
    private sealed class AzureProvider : IBackendTokenProvider
    {
        public void AddAudience(string audience) => throw new AssertFailedException("Unexpected audience.");
        public Task<string> OAuth2Token(string? audience = null) => Task.FromResult(string.Empty);
        public void StartTokenRefresh() { }
    }
}
