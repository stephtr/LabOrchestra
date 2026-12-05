using System.Text.RegularExpressions;

namespace LabOrchestra.Server;

/// <summary>Tracebacks of C# code name the files of the machine that built it ("in /Users/x/src/LabOrchestra/server/.../Foo.cs:line 12"):
/// that is noise for a reader, and a path of somebody's computer. Only the file name and the line are kept.</summary>
public static partial class Tracebacks
{
	[GeneratedRegex(@" in (?:[A-Za-z]:)?[^\r\n:]*?([^/\\\r\n:]+\.cs):line (\d+)")]
	private static partial Regex SourcePath();

	public static string? Tidy(string? traceback) => traceback is null ? null : SourcePath().Replace(traceback, " in $1:line $2");
}
