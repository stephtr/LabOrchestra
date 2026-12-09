using System.Collections;

namespace LabOrchestra.Server.Drivers;

/// <summary>Finds a state that is too large to follow: a list of more than <see cref="MaxList"/> elements (a history, a spectrum) or more
/// than <see cref="MaxValues"/> values in all. Every change of a state goes to every dashboard and into the event log. The same limits and
/// wording as <c>state_size_problems</c> of the Python package; the texts carry no counts, so a list that grows is one problem.</summary>
public static class StateSize
{
	public const int MaxList = 500, MaxValues = 20_000;

	public static List<string> Problems(Dictionary<string, object?> state)
	{
		var problems = new List<string>();
		var total = 0;
		void Walk(object? value, string path)
		{
			total++;
			switch (value)
			{
				case Dictionary<string, object?> map:
					foreach (var (key, item) in map) Walk(item, path.Length == 0 ? key : $"{path}.{key}");
					break;
				case IList list:
					if (list.Count > MaxList)
					{
						problems.Add($"{(path.Length == 0 ? "the state" : path)} is a list of more than {MaxList} elements");
						total += list.Count; // counted, not walked
						return;
					}
					for (var i = 0; i < list.Count; i++) Walk(list[i], $"{path}.{i}");
					break;
			}
		}
		Walk(state, "");
		if (total > MaxValues) problems.Add($"the state holds more than {MaxValues} values");
		return problems;
	}
}
