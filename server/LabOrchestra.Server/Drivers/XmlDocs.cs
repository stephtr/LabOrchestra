using System.Collections.Concurrent;
using System.Reflection;
using System.Xml.Linq;

namespace LabOrchestra.Server.Drivers;

/// <summary>The <c>&lt;summary&gt;</c> comments of a plugin, from the XML file the compiler writes next to its DLL
/// (<c>GenerateDocumentationFile</c>), so that the description of an action in the dashboard and in MCP is what its author wrote.
/// No file, no comment: the documentation is then simply missing, never an error.</summary>
public static class XmlDocs
{
	private static readonly ConcurrentDictionary<string, Dictionary<string, string>> Cache = new();

	public static string? Method(MethodInfo method) => Find("M:" + TypeName(method.DeclaringType!) + "." + method.Name, method.DeclaringType!.Assembly, prefix: true);

	/// <summary>The comment of a property (an option of a driver): the help text under it in the dialog.</summary>
	public static string? Property(PropertyInfo property) => Find("P:" + TypeName(property.DeclaringType!) + "." + property.Name, property.DeclaringType!.Assembly, prefix: false);

	public static string? Type(Type type) => Find("T:" + TypeName(type), type.Assembly, prefix: false);

	/// <summary>The name of a type in a documentation id: a closed generic type by its definition (<c>OscilloscopeBase`2</c>, also for a type
	/// nested in it, such as its part <c>OscilloscopeBase`2.SignalGenerator</c>), a nested type with a dot.</summary>
	private static string TypeName(Type type) =>
		((type.IsGenericType && !type.IsGenericTypeDefinition ? type.GetGenericTypeDefinition() : type).FullName ?? type.Name).Replace('+', '.');

	private static string? Find(string id, Assembly assembly, bool prefix)
	{
		var docs = Load(assembly);
		if (docs.TryGetValue(id, out var exact)) return exact;
		if (!prefix) return null;
		return docs.FirstOrDefault(d => d.Key.StartsWith(id + "(", StringComparison.Ordinal)).Value; // a method with parameters: M:Ns.Type.Name(System.Int32)
	}

	private static Dictionary<string, string> Load(Assembly assembly)
	{
		string? location;
		try { location = assembly.Location; } catch (NotSupportedException) { return []; }
		if (string.IsNullOrEmpty(location)) return [];
		return Cache.GetOrAdd(location, path =>
		{
			var file = Path.ChangeExtension(path, ".xml");
			var found = new Dictionary<string, string>();
			if (!File.Exists(file)) return found;
			try
			{
				foreach (var member in XDocument.Load(file).Descendants("member"))
				{
					var name = member.Attribute("name")?.Value;
					var summary = member.Element("summary");
					if (name is null || summary is null) continue;
					var text = string.Join(" ", summary.Value.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries)); // one line, whitespace collapsed
					if (text.Length > 0) found[name] = text;
				}
			}
			catch (Exception e) when (e is System.Xml.XmlException or IOException) { } // a damaged file: no comments
			return found;
		});
	}
}
