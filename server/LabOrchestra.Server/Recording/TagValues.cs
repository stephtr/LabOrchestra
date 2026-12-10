using System.Globalization;
using System.Text.RegularExpressions;

namespace LabOrchestra.Server.Recording;

/// <summary>A tag typed as a number with a unit ("833 kHz", "3e-7 mbar", "20%") is stored as the number (833) and its unit, which goes into
/// <c>tag_units</c> next to <c>tags</c>: an analysis gets a number, <c>when=</c> compares numbers, and the unit is still there to read. The
/// unit is kept as written (no conversion to a base unit): one word that starts with a letter, %, ° or µ. Anything else stays as it is.</summary>
public static partial class TagValues
{
	[GeneratedRegex(@"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([\p{L}%°µΩ]\S*)\s*$")]
	private static partial Regex NumberWithUnit();

	/// <summary>The tags with such values split, and the units by key (empty when there are none).</summary>
	public static (Dictionary<string, object?> Tags, Dictionary<string, object?> Units) Split(Dictionary<string, object?>? tags)
	{
		var result = new Dictionary<string, object?>();
		var units = new Dictionary<string, object?>();
		foreach (var (key, value) in tags ?? [])
		{
			if (value is string text && NumberWithUnit().Match(text) is { Success: true } m
				&& double.TryParse(m.Groups[1].Value, NumberStyles.Float, CultureInfo.InvariantCulture, out var number) && double.IsFinite(number))
			{
				var digits = m.Groups[1].Value;
				result[key] = digits.IndexOfAny(['.', 'e', 'E']) < 0 && long.TryParse(digits, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out var whole) ? whole : number;
				units[key] = m.Groups[2].Value;
			}
			else result[key] = value;
		}
		return (result, units);
	}
}
