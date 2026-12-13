using System.Reflection;
using System.Runtime.CompilerServices;
using System.Text.Json;
using LabOrchestra.Sdk;

namespace LabOrchestra.Server.Drivers;

public sealed record ActionInfo(string Name, MethodInfo Method, ParameterInfo[] Parameters);

/// <summary>Options, actions and documentation of a driver class, from its properties and methods (the same description a Python
/// device gives: name, type, default, required).</summary>
public static class DriverSchema
{
	public static (Type Options, Type State) TypesOf(Type driver)
	{
		for (var t = driver; t is not null; t = t.BaseType)
			if (t.IsGenericType && t.GetGenericTypeDefinition() == typeof(Device<,>))
				return (t.GetGenericArguments()[0], t.GetGenericArguments()[1]);
		throw new InvalidOperationException($"{driver.Name} must derive from Device<TOptions, TState>");
	}

	public static string TypeName(Type type)
	{
		type = Nullable.GetUnderlyingType(type) ?? type;
		if (type == typeof(bool)) return "bool";
		if (type == typeof(string) || type.IsEnum) return "str";
		if (type == typeof(float) || type == typeof(double) || type == typeof(decimal)) return "float";
		if (type.IsPrimitive && type != typeof(char)) return "int";
		return "json";
	}

	public static IReadOnlyDictionary<string, ActionInfo> Actions(Type driver) =>
		driver.GetMethods(BindingFlags.Public | BindingFlags.Instance)
			.Where(m => m.GetCustomAttribute<ActionAttribute>() is not null)
			.ToDictionary(m => Wire.Name(m.Name), m => new ActionInfo(Wire.Name(m.Name), m, m.GetParameters().Where(p => p.ParameterType != typeof(CancellationToken)).ToArray()));

	/// <summary>The units of the state fields by path ("channels.*.range": "mV"); a list stands for any index with a star.</summary>
	public static Dictionary<string, object?> Units(Type state)
	{
		var found = new Dictionary<string, object?>();
		void Walk(Type type, string prefix, int depth)
		{
			if (depth > 4) return;
			foreach (var p in type.GetProperties(BindingFlags.Public | BindingFlags.Instance))
			{
				var path = prefix + Wire.Name(p.Name);
				var t = p.PropertyType;
				var listOfValues = t.IsGenericType && t.GetGenericTypeDefinition() == typeof(List<>) && (!t.GetGenericArguments()[0].IsClass || t.GetGenericArguments()[0] == typeof(string));
				// a list of numbers carries the unit of its items ("ranges.*": "mV"), as a profile writes it
				if (p.GetCustomAttribute<UnitAttribute>() is { } unit) found[listOfValues ? path + ".*" : path] = unit.Symbol;
				if (t.IsGenericType && t.GetGenericTypeDefinition() == typeof(List<>) && t.GetGenericArguments()[0].IsClass && t.GetGenericArguments()[0] != typeof(string))
					Walk(t.GetGenericArguments()[0], path + ".*.", depth + 1);
				else if (t.IsClass && t != typeof(string) && !t.IsGenericType)
					Walk(t, path + ".", depth + 1);
			}
		}
		Walk(state, "", 0);
		return found;
	}

	/// <summary>The list an option is picked from (see <see cref="OptionChoicesAttribute"/>): value and label of each entry.</summary>
	public static List<Dictionary<string, string>> Choices(Type driver, string option, IReadOnlyDictionary<string, string>? options = null)
	{
		var attribute = driver.GetCustomAttributes<OptionChoicesAttribute>().FirstOrDefault(a => Wire.Name(a.Option) == option)
			?? throw new ArgumentException($"The option \"{option}\" of this driver is not picked from a list");
		// with the options typed so far, if the method takes them (a list that depends on another option), else without
		var withOptions = driver.GetMethod(attribute.Method, BindingFlags.Public | BindingFlags.Static, [typeof(IReadOnlyDictionary<string, string>)]);
		var method = withOptions ?? driver.GetMethod(attribute.Method, BindingFlags.Public | BindingFlags.Static, Type.EmptyTypes)
			?? throw new InvalidOperationException($"{driver.Name} has no public static method {attribute.Method}()");
		object?[]? arguments = withOptions is null ? null : [options ?? new Dictionary<string, string>()];
		try { return ((IEnumerable<Choice>)method.Invoke(null, arguments)!).Select(c => new Dictionary<string, string> { ["value"] = c.Value, ["label"] = c.Label }).ToList(); }
		catch (TargetInvocationException e) when (e.InnerException is not null) { throw new InvalidOperationException(e.InnerException.Message, e.InnerException); }
	}

	public static Dictionary<string, object?> Build(string id, Type driver)
	{
		var (optionsType, _) = TypesOf(driver);
		var json = Wire.NewJson();
		var defaults = Activator.CreateInstance(optionsType)!;
		var config = optionsType.GetProperties(BindingFlags.Public | BindingFlags.Instance).Where(p => p.CanWrite).Select(p =>
		{
			var required = p.GetCustomAttribute<RequiredMemberAttribute>() is not null;
			return (object?)new Dictionary<string, object?>
			{
				["name"] = Wire.Name(p.Name),
				["type"] = TypeName(p.PropertyType),
				["default"] = required ? null : Plain.FromJson(JsonSerializer.SerializeToElement(p.GetValue(defaults), json)),
				["required"] = required,
				["choices"] = driver.GetCustomAttributes<OptionChoicesAttribute>().Any(a => Wire.Name(a.Option) == Wire.Name(p.Name)),
				["choices_depend_on"] = driver.GetCustomAttributes<OptionChoicesAttribute>().FirstOrDefault(a => Wire.Name(a.Option) == Wire.Name(p.Name)) is { DependsOn.Length: > 0 } a
					? a.DependsOn.Select(Wire.Name).ToList() : null,
			};
		}).ToList();
		// a device with channels can name them (the host puts the names into the state): offered as an option, nothing to declare in a driver
		static bool HasChannels(Type type) => type.GetProperty("Channels") is { } channels && typeof(System.Collections.IList).IsAssignableFrom(channels.PropertyType);
		var stateType = TypesOf(driver).State;
		if (HasChannels(stateType) || stateType.GetProperties().Any(p => p.PropertyType.IsClass && p.PropertyType != typeof(string) && HasChannels(p.PropertyType))) // also under a mounted profile
			config.Add(new Dictionary<string, object?> { ["name"] = ChannelNames.Option, ["type"] = "json", ["default"] = new List<object?>(), ["required"] = false });
		var actions = Actions(driver).Values.OrderBy(a => a.Name).Select(a => (object?)new Dictionary<string, object?>
		{
			["name"] = a.Name,
			["doc"] = XmlDocs.Method(a.Method),
			["channels"] = a.Method.GetCustomAttribute<ActionAttribute>()?.Channels,
			["params"] = a.Parameters.Select(p => (object?)new Dictionary<string, object?>
			{
				["name"] = Wire.Name(p.Name!),
				["type"] = TypeName(p.ParameterType),
				["default"] = p.HasDefaultValue && p.DefaultValue is not null ? Plain.FromJson(JsonSerializer.SerializeToElement(p.DefaultValue, json)) : null,
				["required"] = !p.HasDefaultValue,
			}).ToList(),
		}).ToList();
		return new()
		{
			["id"] = id,
			["class"] = driver.Name,
			["doc"] = driver.GetCustomAttribute<DriverAttribute>()?.Description ?? XmlDocs.Type(driver),
			["widget"] = driver.GetCustomAttribute<DriverAttribute>()?.Widget,
			["kind"] = "device",
			["laborchestra_version"] = typeof(Device).Assembly.GetName().Version?.ToString(3),
			["config"] = config,
			["actions"] = actions,
			["persist"] = new List<object?>(),
			["profiles"] = driver.GetCustomAttributes<ProfileAttribute>(inherit: true).Select(p => (object?)new Dictionary<string, object?> { ["name"] = p.Name, ["version"] = p.Version, ["at"] = p.At is null ? null : Wire.Name(p.At) }.Where(kv => kv.Value is not null).ToDictionary(kv => kv.Key, kv => kv.Value)).ToList(),
			["units"] = Units(TypesOf(driver).State),
			["streams"] = new List<object?>(),
		};
	}
}
