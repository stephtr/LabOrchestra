namespace LabOrchestra.Tray.Core.Updates;

/// <summary>The order of versions, as semantic versioning has it: 1.10.0 is newer than 1.9.0, and 1.2.0 is newer than 1.2.0-rc.2, which is
/// newer than 1.2.0-rc.1.</summary>
public static class ReleaseVersion
{
	public static int Compare(string a, string b)
	{
		var (left, right) = (Split(a), Split(b));
		for (var i = 0; i < 3; i++)
			if (CompareNumbers(left.Core[i], right.Core[i]) is var order and not 0) return order;
		if (left.Suffix.Length == 0 || right.Suffix.Length == 0) return right.Suffix.Length.CompareTo(left.Suffix.Length) switch { > 0 => 1, < 0 => -1, _ => 0 };
		for (var i = 0; i < Math.Min(left.Suffix.Length, right.Suffix.Length); i++)
		{
			var (x, y) = (left.Suffix[i], right.Suffix[i]);
			var (xNumber, yNumber) = (x.All(char.IsAsciiDigit), y.All(char.IsAsciiDigit));
			var order = xNumber && yNumber ? CompareNumbers(x, y) : xNumber ? -1 : yNumber ? 1 : Math.Sign(string.CompareOrdinal(x, y));
			if (order != 0) return order;
		}
		return left.Suffix.Length.CompareTo(right.Suffix.Length);
	}

	private static (string[] Core, string[] Suffix) Split(string version)
	{
		if (!InstallLayout.IsVersion(version)) throw new ArgumentException($"'{version}' is not a version");
		var dash = version.IndexOf('-');
		return dash < 0 ? (version.Split('.'), []) : (version[..dash].Split('.'), version[(dash + 1)..].Split('.'));
	}

	// digits of any length: no number type to overflow
	private static int CompareNumbers(string a, string b)
	{
		var (x, y) = (a.TrimStart('0'), b.TrimStart('0'));
		return x.Length != y.Length ? x.Length.CompareTo(y.Length) : Math.Sign(string.CompareOrdinal(x, y));
	}
}
