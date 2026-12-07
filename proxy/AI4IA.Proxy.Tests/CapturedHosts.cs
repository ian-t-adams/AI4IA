using Microsoft.Extensions.Logging.Abstractions;
using SimpleL7Proxy.Backend;

namespace AI4IA.Proxy.Tests;

// Capture the production loader's HostConfigs and use real categorization,
// without activating circuits or background services.
internal sealed class CapturedHosts : IHostHealthCollection
{
    private readonly List<HostConfig> _configs = [];
    public HostCollectionSnapshot Current { get; private set; } = HostCollectionSnapshot.Empty;
    public void StageHost(HostConfig config) => _configs.Add(config);
    public void Activate() => Current = HostCollectionSnapshot.Build(_configs, NullLogger.Instance);
    public void ReplaceConfiguration(IEnumerable<HostConfig> configs, IEnumerable<PathRouteDefinition> routes) =>
        Current = HostCollectionSnapshot.Build(configs, routes, NullLogger.Instance);
    public void LoadFromConfig(IEnumerable<HostConfig> configs) => throw new AssertFailedException("Unexpected reload.");
    public BaseHostHealth AddHost(HostConfig config) => throw new AssertFailedException("Unexpected host add.");
    public bool RemoveHost(Guid id) => throw new AssertFailedException("Unexpected host removal.");
    public bool UpdateHost(Guid id, Action<HostConfig> mutate) => throw new AssertFailedException("Unexpected host update.");
}
