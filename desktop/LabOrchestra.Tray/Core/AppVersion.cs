using System.Reflection;

namespace LabOrchestra.Tray.Core;

/// <summary>The version of this tray app, which is the version of the LabOrchestra it belongs to (0.1.0-alpha.1).</summary>
public static class AppVersion
{
	public static string Text { get; } = typeof(AppVersion).Assembly.GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion.Split('+')[0] ?? "unknown";
}
