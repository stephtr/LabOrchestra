using System.Reflection;
using System.Text.Json;

namespace LabOrchestra.Server;

/// <summary>Where the files are that come with LabOrchestra (client, tools, the laborchestra Python package). Two ways to run it: as a <b>release</b>
/// (a folder made by packaging/package.py, marked by <c>release.json</c> next to the server) that uses only what it brought, never something that
/// happens to lie around it; or from a <b>source checkout</b>, where they are looked for in the repository.</summary>
public sealed class Install
{
	public const string Marker = "release.json";

	public string Root { get; }
	public bool IsRelease { get; }
	private readonly string[] _searchFrom;

	public Install(string root, params string[] searchFrom)
	{
		Root = root;
		IsRelease = File.Exists(Path.Combine(root, Marker));
		_searchFrom = searchFrom.Length > 0 ? searchFrom : [Directory.GetCurrentDirectory(), root];
	}

	public static Install Current { get; } = new(AppContext.BaseDirectory);

	/// <summary>The version of LabOrchestra as people read it (0.1.0-alpha.1): the one in Directory.Build.props, without the commit that the build adds.</summary>
	public static string VersionText { get; } = typeof(Install).Assembly.GetCustomAttribute<System.Reflection.AssemblyInformationalVersionAttribute>()?.InformationalVersion.Split('+')[0]
		?? typeof(Install).Assembly.GetName().Version?.ToString(3) ?? "unknown";

	/// <summary>The built web client (a folder with index.html), or null.</summary>
	public string? ClientDir =>
		IsRelease ? Existing(Path.Combine(Root, "client"), "index.html")
		: Upwards(dir => Existing(Path.Combine(dir, "client", "dist"), "index.html"));

	/// <summary>The laborchestra package that Python environments get: the release's wheel, in a checkout the folder <c>python/</c>.</summary>
	public string? PythonPackage =>
		IsRelease ? (Directory.Exists(Path.Combine(Root, "python")) ? Directory.EnumerateFiles(Path.Combine(Root, "python"), "laborchestra-*.whl").Order().LastOrDefault() : null)
		: Upwards(dir => File.Exists(Path.Combine(dir, "python", "pyproject.toml")) && Directory.Exists(Path.Combine(dir, "python", "src", "laborchestra")) ? Path.Combine(dir, "python") : null);

	/// <summary>A program that comes with a release (<c>tools/uv</c>, <c>tools/esbuild</c>); null in a checkout, or if the release has none.</summary>
	public string? BundledTool(string name)
	{
		if (!IsRelease) return null;
		var file = Path.Combine(Root, "tools", OperatingSystem.IsWindows() ? name + ".exe" : name);
		return File.Exists(file) ? file : null;
	}

	/// <summary>The esbuild of the client's node_modules (checkouts only).</summary>
	public string? CheckoutEsbuild => IsRelease ? null : Upwards(dir =>
	{
		var candidate = Path.Combine(dir, "client", "node_modules", ".bin", OperatingSystem.IsWindows() ? "esbuild.cmd" : "esbuild");
		return File.Exists(candidate) ? candidate : null;
	});

	/// <summary>The workspace when none is named: Documents/LabOrchestra; in a checkout its example <c>workspace/</c>.</summary>
	public string DefaultWorkspace(string documents) =>
		(IsRelease ? null : Upwards(dir => Existing(Path.Combine(dir, "workspace"), "devices.json"))) ?? Path.Combine(documents, "LabOrchestra");

	private static string? Existing(string folder, string file) => File.Exists(Path.Combine(folder, file)) ? folder : null;

	private string? Upwards(Func<string, string?> look)
	{
		foreach (var start in _searchFrom)
			for (var dir = new DirectoryInfo(start); dir is not null; dir = dir.Parent)
				if (look(dir.FullName) is { } found) return found;
		return null;
	}
}
