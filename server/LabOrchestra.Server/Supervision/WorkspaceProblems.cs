namespace LabOrchestra.Server.Supervision;

/// <summary>The files of the workspace that could not be read, and why: devices.json (then no device of it runs), view files, presets.json.
/// Each is left untouched until it is fixed by hand. For MCP's get_problems; the dashboard learns the same from get_info, the views and the presets.</summary>
public sealed class WorkspaceProblems(Workspace workspace, ViewStore views, Procedures.ProcedureService procedures)
{
	public List<Dictionary<string, object?>> List()
	{
		var problems = Of(workspace);
		problems.AddRange(views.Broken.OrderBy(v => v.Key, StringComparer.Ordinal).Select(v => Problem($"views/{v.Key}.json", v.Value)));
		if (procedures.Presets.List().Problem is { } presets) problems.Add(Problem("presets.json", presets));
		return problems;
	}

	/// <summary>The problem of devices.json, as get_info gives it to the dashboard.</summary>
	public static List<Dictionary<string, object?>> Of(Workspace workspace) => workspace.Problem is { } problem ? [Problem("devices.json", problem)] : [];

	private static Dictionary<string, object?> Problem(string file, string message) => new() { ["file"] = file, ["message"] = message };
}
