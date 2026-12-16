using System.Reflection;
using System.Runtime.CompilerServices;
using System.Text.Json;
using LabOrchestra.Sdk;

namespace LabOrchestra.Server.Drivers;

/// <summary>An action of a driver: <paramref name="Part"/> is the property of the device that holds the part the method belongs to (null for
/// an action of the device itself).</summary>
public sealed record ActionInfo(string Name, MethodInfo Method, ParameterInfo[] Parameters, PropertyInfo? Part = null);

/// <summary>A part of a driver (see <see cref="Part"/>): the property of the device that holds it, its mount (the property's name on the wire)
/// and the type of its state.</summary>
public sealed record PartInfo(string Mount, PropertyInfo Property, Type State);

/// <summary>Options, actions and documentation of a driver class, from its properties and methods (the same description a Python
/// device gives: name, type, default, required).</summary>
public static partial class DriverSchema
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

	/// <summary>The built-in widget of the SDK's base class the driver derives from (an oscilloscope, a camera), so that a driver need not say it.</summary>
	private static string? BaseWidget(Type driver)
	{
		for (var t = driver.BaseType; t is not null; t = t.BaseType)
			if (t.IsGenericType && t.GetGenericTypeDefinition() is var g && g.Assembly == typeof(Device).Assembly)
			{
				if (g == typeof(Sdk.Oscilloscopes.OscilloscopeBase<>) || g == typeof(Sdk.Oscilloscopes.OscilloscopeBase<,>)) return "oscilloscope";
				if (g == typeof(Sdk.Imaging.CameraBase<>) || g == typeof(Sdk.Imaging.CameraBase<,>)) return "camera";
			}
		return null;
	}

	[System.Text.RegularExpressions.GeneratedRegex("^[a-z][a-z0-9]*(_[a-z0-9]+)*$")]
	private static partial System.Text.RegularExpressions.Regex SnakeCase();

	/// <summary>The parts of a driver: its public properties whose type derives from <see cref="Part{TDevice, TState}"/>. The part's state appears
/// at the mount, so the device's own state must not have a property of that name.</summary>
	public static List<PartInfo> Parts(Type driver)
	{
		var (_, state) = TypesOf(driver);
		var stateNames = state.GetProperties(BindingFlags.Public | BindingFlags.Instance).Select(p => Wire.Name(p.Name)).ToHashSet();
		var parts = new List<PartInfo>();
		foreach (var property in driver.GetProperties(BindingFlags.Public | BindingFlags.Instance).Where(p => typeof(Part).IsAssignableFrom(p.PropertyType)))
		{
			var mount = Wire.Name(property.Name);
			if (!SnakeCase().IsMatch(mount)) throw new InvalidOperationException($"{driver.Name}.{property.Name}: the mount '{mount}' of a part must be snake_case");
			if (stateNames.Contains(mount))
				throw new InvalidOperationException($"{driver.Name}.{property.Name} is a part mounted at '{mount}', and the state ({state.Name}) has a property of that name too: the part's own state appears there, so rename one of them");
			if (!property.CanRead || property.GetMethod is not { IsPublic: true }) throw new InvalidOperationException($"{driver.Name}.{property.Name}: a part needs a public getter");
			var partState = PartState(property.PropertyType)
				?? throw new InvalidOperationException($"{driver.Name}.{property.Name}: a part derives from Part<TDevice, TState>");
			parts.Add(new PartInfo(mount, property, partState));
		}
		return parts;
	}

	private static Type? PartState(Type part)
	{
		for (var t = part; t is not null; t = t.BaseType)
			if (t.IsGenericType && t.GetGenericTypeDefinition() == typeof(Part<,>)) return t.GetGenericArguments()[1];
		return null;
	}

	/// <summary>The units of a driver's state: its own, and those of its parts with the mount in front (<c>generator.channels.*.frequency</c>).</summary>
	public static Dictionary<string, object?> DriverUnits(Type driver)
	{
		var found = Units(TypesOf(driver).State);
		foreach (var part in Parts(driver))
			foreach (var (path, unit) in Units(part.State)) found[part.Mount + "." + path] = unit;
		return found;
	}

	/// <summary>The actions of a driver by their name on the wire: those of the device (<c>set_range</c>) and those of its parts, with the mount
	/// in front (<c>generator.set_frequency</c>).</summary>
	public static IReadOnlyDictionary<string, ActionInfo> Actions(Type driver)
	{
		var found = new Dictionary<string, ActionInfo>();
		void Add(Type type, string prefix, PropertyInfo? part)
		{
			foreach (var m in type.GetMethods(BindingFlags.Public | BindingFlags.Instance).Where(m => m.GetCustomAttribute<ActionAttribute>() is not null))
			{
				var own = Wire.Name(m.Name);
				if (!SnakeCase().IsMatch(own)) throw new InvalidOperationException($"{type.Name}.{m.Name}: the action's name on the wire, '{own}', is not snake_case");
				var name = prefix + own;
				var parameterNames = m.GetParameters().Where(p => p.ParameterType != typeof(CancellationToken)).Select(p => Wire.Name(p.Name!)).ToList();
				// a script reaches an action as an attribute of its owner (and of each channel, for a channel's action): a member of that name wins
				var members = new HashSet<string>(prefix.Length == 0 ? ChannelNames.DeviceMembers : ChannelNames.PartMembers);
				if (parameterNames.FirstOrDefault() == "channel") members.UnionWith(ChannelNames.ChannelMembers);
				if (members.Contains(own))
					throw new InvalidOperationException($"{type.Name}.{m.Name}: '{own}' is LabOrchestra's own in a script (lab.<device>.{prefix}{own}), so this action could not be "
						+ $"called by its name there: choose another name (taken: {string.Join(", ", members.Order())})");
				if (parameterNames.IndexOf("channel") > 0)
					throw new InvalidOperationException($"{type.Name}.{m.Name}: 'channel' is the framework's word for the channel an action addresses and must be the first parameter "
						+ $"(callers name the channel apart: lab.<device>.<channel>.{own}(...)); call this one something else");
				if (found.ContainsKey(name)) throw new InvalidOperationException($"{type.Name} has two actions called '{name}' (overloads are not possible: give them different names)");
				found[name] = new ActionInfo(name, m, m.GetParameters().Where(p => p.ParameterType != typeof(CancellationToken)).ToArray(), part);
			}
		}
		Add(driver, "", null);
		foreach (var part in Parts(driver)) Add(part.Property.PropertyType, part.Mount + ".", part.Property);
		return found;
	}

	/// <summary>The profiles a driver claims: those of its own class, and those of its parts with their mount (<c>at</c>).</summary>
	public static List<(ProfileAttribute Profile, string? At)> Profiles(Type driver) =>
		[.. driver.GetCustomAttributes<ProfileAttribute>(inherit: true).Select(p => (p, (string?)null)),
			.. Parts(driver).SelectMany(part => part.Property.PropertyType.GetCustomAttributes<ProfileAttribute>(inherit: true).Select(p => (p, (string?)part.Mount)))];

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

	/// <summary>Whether <paramref name="source"/> names a list LabOrchestra makes (<c>serial_ports</c>, <c>ip_addresses</c>, <c>devices</c>, <c>devices:&lt;profile&gt;</c>)
	/// rather than a lookup method of the driver; the same rule as Python's <c>laborchestra._choices.is_kind</c>.</summary>
	public static bool IsChoiceKind(string source) =>
		source is "serial_ports" or "ip_addresses" or "devices" || (source.StartsWith("devices:", StringComparison.Ordinal) && ProfileName().IsMatch(source[8..]));

	[System.Text.RegularExpressions.GeneratedRegex("^[a-z][a-z0-9]*(_[a-z0-9]+)*$")]
	private static partial System.Text.RegularExpressions.Regex ProfileName();

	/// <summary>The options of a driver that are picked from a list (by wire name): where the list comes from and the options it depends on.
	/// Declared on the option's property (<see cref="ChoicesAttribute"/>, <see cref="SerialPortAttribute"/>, <see cref="DeviceRefAttribute"/>), or
	/// in the older form on the driver class (<c>OptionChoicesAttribute</c>), which is still read. A lookup that is not a public static method of
	/// the driver is an error that says so.</summary>
	public static Dictionary<string, (string Source, List<string> DependsOn)> ChoiceSources(Type driver)
	{
		var found = new Dictionary<string, (string Source, List<string> DependsOn)>();
		foreach (var p in TypesOf(driver).Options.GetProperties(BindingFlags.Public | BindingFlags.Instance))
			if (p.GetCustomAttribute<ChoicesAttribute>(inherit: true) is { } a)
				found[Wire.Name(p.Name)] = (a.Source, a.DependsOn.Select(Wire.Name).ToList());
#pragma warning disable CS0618 // the older form is read on purpose
		foreach (var a in driver.GetCustomAttributes<OptionChoicesAttribute>())
			if (!found.TryAdd(Wire.Name(a.Option), (a.Method, a.DependsOn.Select(Wire.Name).ToList())) && found[Wire.Name(a.Option)].Source != a.Method)
				throw new InvalidOperationException($"{driver.Name}: the option {Wire.Name(a.Option)} has its list twice, on the property and in [OptionChoices]: keep the one on the property");
#pragma warning restore CS0618
		foreach (var (option, (source, _)) in found)
			if (!IsChoiceKind(source) && driver.GetMethods(BindingFlags.Public | BindingFlags.Static).All(m => m.Name != source))
				throw new InvalidOperationException($"{driver.Name}: the list of the option {option} is \"{source}\": that is neither a list LabOrchestra makes " +
					$"(serial_ports, ip_addresses, devices, devices:<profile>) nor a public static method of {driver.Name}");
		return found;
	}

	/// <summary>The list an option is picked from, found by the driver's own method (see <see cref="ChoicesAttribute"/>): value and label of each entry.</summary>
	public static List<Dictionary<string, string>> Choices(Type driver, string option, IReadOnlyDictionary<string, string>? options = null)
	{
		if (!ChoiceSources(driver).TryGetValue(option, out var found) || IsChoiceKind(found.Source))
			throw new ArgumentException($"The option \"{option}\" of this driver has no list of its own");
		// with the options typed so far, if the method takes them (a list that depends on another option), else without
		var withOptions = driver.GetMethod(found.Source, BindingFlags.Public | BindingFlags.Static, [typeof(IReadOnlyDictionary<string, string>)]);
		var method = withOptions ?? driver.GetMethod(found.Source, BindingFlags.Public | BindingFlags.Static, Type.EmptyTypes)
			?? throw new InvalidOperationException($"{driver.Name} has no public static method {found.Source}()");
		object?[]? arguments = withOptions is null ? null : [options ?? new Dictionary<string, string>()];
		try { return ((IEnumerable<Choice>)method.Invoke(null, arguments)!).Select(c => new Dictionary<string, string> { ["value"] = c.Value, ["label"] = c.Label }).ToList(); }
		catch (TargetInvocationException e) when (e.InnerException is not null) { throw new InvalidOperationException(e.InnerException.Message, e.InnerException); }
	}

	public static Dictionary<string, object?> Build(string id, Type driver)
	{
		var (optionsType, _) = TypesOf(driver);
		var json = Wire.NewJson();
		var defaults = Activator.CreateInstance(optionsType)!;
		var lists = ChoiceSources(driver);
		var config = optionsType.GetProperties(BindingFlags.Public | BindingFlags.Instance).Where(p => p.CanWrite).Select(p =>
		{
			var required = p.GetCustomAttribute<RequiredMemberAttribute>() is not null;
			return (object?)new Dictionary<string, object?>
			{
				["name"] = Wire.Name(p.Name),
				["type"] = TypeName(p.PropertyType),
				["default"] = required ? null : Plain.FromJson(JsonSerializer.SerializeToElement(p.GetValue(defaults), json)),
				["required"] = required,
				// a list LabOrchestra makes by its name, else "lookup": the driver's own method finds it (list_choices); as a Python device says it
				["choices"] = lists.TryGetValue(Wire.Name(p.Name), out var list) ? IsChoiceKind(list.Source) ? list.Source : "lookup" : null,
				["choices_depend_on"] = list.DependsOn is { Count: > 0 } depends ? depends : null,
				["doc"] = XmlDocs.Property(p),
			};
		}).ToList();
		// a device with channels can name them (the host puts the names into the state): offered as an option, nothing to declare in a driver
		static bool HasChannels(Type type) => type.GetProperty("Channels") is { } channels && typeof(System.Collections.IList).IsAssignableFrom(channels.PropertyType);
		var stateType = TypesOf(driver).State;
		if (HasChannels(stateType) || stateType.GetProperties().Any(p => p.PropertyType.IsClass && p.PropertyType != typeof(string) && HasChannels(p.PropertyType))) // also under a mounted profile
		{
			// a driver may give its channels default labels as a property ChannelNames of its options (as a Python driver's class attribute channel_names)
			if (!config.Any(o => o is Dictionary<string, object?> d && Equals(d["name"], ChannelNames.Option)))
				config.Add(new Dictionary<string, object?> { ["name"] = ChannelNames.Option, ["type"] = "json", ["default"] = new List<object?>(), ["required"] = false });
			if (Profiles(driver).Any(p => p.Profile.Name == "positioner")) // a positioner's channel can be turned round on the screen
				config.Add(new Dictionary<string, object?> { ["name"] = ChannelNames.InvertedOption, ["type"] = "json", ["default"] = new List<object?>(), ["required"] = false });
		}
		var actions = Actions(driver).Values.OrderBy(a => a.Name).Select(a => (object?)new Dictionary<string, object?>
		{
			["name"] = a.Name,
			["doc"] = XmlDocs.Method(a.Method),
			["of_channel"] = a.Parameters.Length > 0 && Wire.Name(a.Parameters[0].Name!) == "channel", // the action of one channel: read by every consumer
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
			["widget"] = driver.GetCustomAttribute<DriverAttribute>()?.Widget ?? BaseWidget(driver),
			["kind"] = "device",
			["laborchestra_version"] = typeof(Device).Assembly.GetName().Version?.ToString(3),
			["config"] = config,
			["actions"] = actions,
			["persist"] = new List<object?>(),
			["profiles"] = Profiles(driver).Select(p => (object?)new Dictionary<string, object?> { ["name"] = p.Profile.Name, ["version"] = p.Profile.Version, ["at"] = p.At }.Where(kv => kv.Value is not null).ToDictionary(kv => kv.Key, kv => kv.Value)).ToList(),
			["units"] = DriverUnits(driver),
			["streams"] = new List<object?>(),
		};
	}
}
