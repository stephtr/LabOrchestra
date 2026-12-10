using System.Globalization;
using System.Text;
using System.Text.Json;
using System.Xml.Linq;
using LabOrchestra.Sdk.Imaging;

namespace LabOrchestra.Plugins.GenTL.GenApi;

/// <summary>The registers of a device (the memory behind the remote port of a GenTL device, or a simulated one).</summary>
public interface IPort
{
	void Read(long address, Span<byte> buffer);
	void Write(long address, ReadOnlySpan<byte> data);
}

/// <summary>
/// The features of a GenICam camera, read from the XML description the camera carries: a small implementation of the GenApi standard (EMVA GenICam 3), enough for the
/// standard features (SFNC) of GigE Vision and USB3 Vision cameras. Nodes of the kinds Integer, Float, Boolean, Enumeration, Command, String, IntReg, MaskedIntReg,
/// FloatReg, StringReg, Register, SwissKnife, IntSwissKnife, Converter, IntConverter and Category are understood, with their value, limits, access, availability and lock
/// references (<c>pValue</c>, <c>pMin</c>, <c>pIsAvailable</c>, ...). Nothing is cached: a read goes to the camera, so features that depend on each other are always consistent.
/// Nodes inside a <c>Group</c> count as any others (descriptions use groups only to sort their nodes), and each <c>StructEntry</c> of a <c>StructReg</c> is a MaskedIntReg of
/// its own (the register's address, length, port and endianness, its own bits and access).
/// Not supported (a node using them is reported when it is read, the rest works): Port nodes other than the one port, selectors beyond their effect through <c>pIndex</c>,
/// event and chunk features, the Cachable and PollingTime attributes (ignored).
/// </summary>
public sealed class NodeMap
{
	private static readonly HashSet<string> ValueKinds = ["Integer", "Float", "Boolean", "Enumeration", "Command", "String", "IntReg", "MaskedIntReg", "FloatReg", "StringReg", "Register",
		"SwissKnife", "IntSwissKnife", "Converter", "IntConverter"];
	private readonly Dictionary<string, XElement> _nodes = new();
	private readonly Dictionary<string, string> _categoryOf = new();
	private readonly Dictionary<string, string> _literals = new();
	private readonly IPort _port;
	private readonly object _lock = new();

	public NodeMap(string xml, IPort port)
	{
		_port = port;
		var document = XDocument.Parse(xml);
		Add(document.Root!.Elements());
		foreach (var category in _nodes.Values.Where(e => e.Name.LocalName == "Category"))
			foreach (var feature in category.Elements().Where(e => e.Name.LocalName == "pFeature"))
				_categoryOf.TryAdd(feature.Value.Trim(), category.Attribute("Name")!.Value);
	}

	private void Add(IEnumerable<XElement> elements)
	{
		foreach (var element in elements)
		{
			switch (element.Name.LocalName)
			{
				case "Group": Add(element.Elements()); continue;
				case "StructReg": Add(Entries(element)); continue;
			}
			var name = element.Attribute("Name")?.Value;
			if (name is null) continue;
			_nodes[name] = element;
		}
	}

	/// <summary>The entries of a StructReg as MaskedIntRegs: the entry's own elements (bits, access, tool tip, ...) first, so that they win over the register's.</summary>
	private static IEnumerable<XElement> Entries(XElement register)
	{
		var shared = register.Elements().Where(c => c.Name.LocalName != "StructEntry").ToList();
		foreach (var entry in register.Elements().Where(c => c.Name.LocalName == "StructEntry"))
		{
			var own = entry.Elements().ToList();
			var names = own.Select(c => c.Name.LocalName).ToHashSet();
			yield return new XElement(register.Name.Namespace + "MaskedIntReg", entry.Attributes(),
				own.Select(c => new XElement(c)), shared.Where(c => !names.Contains(c.Name.LocalName)).Select(c => new XElement(c)));
		}
	}

	/// <summary>The formulas of the description that cannot be read (a syntax this engine does not know), as "node: problem"; each is evaluated once with every
	/// variable 1, nothing is read from the camera. A node with such a formula fails only when it is used, so this lists them all at once.</summary>
	public List<string> FormulaProblems()
	{
		var problems = new List<string>();
		foreach (var (name, node) in _nodes)
			foreach (var formula in node.Elements().Where(c => c.Name.LocalName is "Formula" or "FormulaTo" or "FormulaFrom" or "Expression"))
				try
				{
					var declared = Children(node, "pVariable").Concat(Children(node, "Expression")).Select(v => v.Attribute("Name")?.Value).ToHashSet();
					Formula.Evaluate(formula.Value.Trim(), v => v is "TO" or "FROM" or "VALUE" || declared.Contains(v) || _nodes.ContainsKey(v) ? 1 : throw new FormatException($"uses the unknown variable {v} (declared: {(declared.Count == 0 ? "none" : string.Join(", ", declared))})"));
				}
				catch (FormatException e) { problems.Add($"{name}: {e.Message}"); }
				catch (Exception) { } // a value problem (an unknown function argument count, ...) is not a syntax problem
		return problems;
	}

	public bool Has(string name) => _nodes.TryGetValue(name, out var e) && ValueKinds.Contains(e.Name.LocalName);

	// --- reading --------------------------------------------------------------------------------------------------------

	private XElement Node(string name) => _nodes.TryGetValue(name, out var e) ? e : throw new ArgumentException($"The camera has no feature '{name}'");
	private static string Kind(XElement e) => e.Name.LocalName;
	private static XElement? Child(XElement e, string name) => e.Elements().FirstOrDefault(c => c.Name.LocalName == name);
	private static string? Text(XElement e, string name) => Child(e, name)?.Value.Trim();
	private static IEnumerable<XElement> Children(XElement e, string name) => e.Elements().Where(c => c.Name.LocalName == name);

	private static double Number(string text)
	{
		text = text.Trim();
		if (text.StartsWith("0x", StringComparison.OrdinalIgnoreCase)) return Convert.ToInt64(text[2..], 16);
		return double.Parse(text, NumberStyles.Float, CultureInfo.InvariantCulture);
	}

	/// <summary>The numeric value of a node (integers, floats, booleans, the value of an enumeration).</summary>
	public double Read(string name) { lock (_lock) return ReadNode(Node(name)); }

	private double ReadNode(XElement e)
	{
		var kind = Kind(e);
		switch (kind)
		{
			case "Integer": case "Float": case "Boolean": case "Enumeration": case "Command": case "String":
				if (Text(e, "pValue") is { } target) return ReadNode(Node(target));
				if (_literals.TryGetValue(e.Attribute("Name")!.Value, out var literal)) return Number(literal);
				return Text(e, "Value") is { } v ? Number(v) : 0;
			case "IntReg": case "MaskedIntReg": return ReadInteger(e);
			case "FloatReg": return ReadFloat(e);
			case "SwissKnife": case "IntSwissKnife": return Formula.Evaluate(Text(e, "Formula") ?? throw new FormatException($"{Name(e)} has no formula"), Variables(e, null));
			case "Converter": case "IntConverter":
			{
				var raw = ReadNode(Node(Text(e, "pValue") ?? throw new FormatException($"{Name(e)} has no pValue")));
				return Formula.Evaluate(Text(e, "FormulaFrom") ?? "TO", Variables(e, ("TO", raw)));
			}
			default: throw new NotSupportedException($"The feature {Name(e)} is a {kind}, which cannot be read as a number");
		}
	}

	private static string Name(XElement e) => e.Attribute("Name")?.Value ?? "?";

	private Func<string, double> Variables(XElement e, (string Name, double Value)? extra)
	{
		var named = Children(e, "pVariable").ToDictionary(v => v.Attribute("Name")!.Value, v => v.Value.Trim());
		// <Expression Name="X">formula</Expression>: a variable that is itself a formula of the other variables (and of other expressions)
		var expressions = Children(e, "Expression").ToDictionary(v => v.Attribute("Name")!.Value, v => v.Value.Trim());
		Func<string, double>? resolve = null;
		resolve = name =>
		{
			if (extra is { } x && x.Name == name) return x.Value;
			if (named.TryGetValue(name, out var target)) return ReadNode(Node(target));
			if (expressions.TryGetValue(name, out var expression)) return Formula.Evaluate(expression, resolve!);
			if (name == "VALUE" && Text(e, "pValue") is { } p) return ReadNode(Node(p));
			if (_nodes.ContainsKey(name)) return ReadNode(Node(name));
			throw new FormatException($"The formula of {Name(e)} uses the unknown variable {name} (formula: {Text(e, "Formula") ?? Text(e, "FormulaFrom") ?? Text(e, "FormulaTo")}; declared variables: {(named.Count + expressions.Count == 0 ? "none" : string.Join(", ", named.Keys.Concat(expressions.Keys)))})");
		};
		return resolve;
	}

	private long Address(XElement e)
	{
		double address = 0;
		foreach (var a in Children(e, "Address")) address += Number(a.Value);
		foreach (var a in Children(e, "pAddress")) address += ReadNode(Node(a.Value.Trim()));
		foreach (var index in Children(e, "pIndex"))
		{
			var offset = index.Attribute("Offset")?.Value is { } o ? Number(o) : Number(Text(e, "Length") ?? "0");
			address += ReadNode(Node(index.Value.Trim())) * offset;
		}
		return (long)address;
	}

	private int Length(XElement e) => (int)(Text(e, "pLength") is { } p ? ReadNode(Node(p)) : Number(Text(e, "Length") ?? throw new FormatException($"{Name(e)} has no length")));
	private static bool BigEndian(XElement e) => Text(e, "Endianess") == "BigEndian";

	private byte[] ReadBytes(XElement e)
	{
		var buffer = new byte[Length(e)];
		_port.Read(Address(e), buffer);
		return buffer;
	}

	private static ulong ToUnsigned(byte[] bytes, bool bigEndian)
	{
		ulong v = 0;
		if (bigEndian) foreach (var b in bytes) v = (v << 8) | b;
		else for (var i = bytes.Length - 1; i >= 0; i--) v = (v << 8) | bytes[i];
		return v;
	}

	private static byte[] FromUnsigned(ulong value, int length, bool bigEndian)
	{
		var bytes = new byte[length];
		for (var i = 0; i < length; i++) bytes[bigEndian ? length - 1 - i : i] = (byte)(value >> (8 * i));
		return bytes;
	}

	private static (int Shift, int Width) Mask(XElement e, int length)
	{
		var bits = length * 8;
		var lsb = Text(e, "Bit") is { } bit ? (int)Number(bit) : (int)Number(Text(e, "LSB") ?? "0");
		var msb = Text(e, "Bit") is { } bit2 ? (int)Number(bit2) : (int)Number(Text(e, "MSB") ?? (bits - 1).ToString());
		var lo = Math.Min(lsb, msb);
		var hi = Math.Max(lsb, msb);
		return (BigEndian(e) ? bits - 1 - hi : lo, hi - lo + 1);
	}

	private double ReadInteger(XElement e)
	{
		var bytes = ReadBytes(e);
		var big = BigEndian(e);
		var raw = ToUnsigned(bytes, big);
		if (Kind(e) == "MaskedIntReg")
		{
			var (shift, width) = Mask(e, bytes.Length);
			raw = (raw >> shift) & (width >= 64 ? ulong.MaxValue : (1UL << width) - 1);
			if (Text(e, "Sign") == "Signed" && width < 64 && (raw & (1UL << (width - 1))) != 0) return (long)(raw | (ulong.MaxValue << width));
			return raw;
		}
		if (Text(e, "Sign") == "Signed" && bytes.Length < 8 && (raw & (1UL << (bytes.Length * 8 - 1))) != 0) return (long)(raw | (ulong.MaxValue << (bytes.Length * 8)));
		return Text(e, "Sign") == "Signed" ? (long)raw : raw;
	}

	private double ReadFloat(XElement e)
	{
		var bytes = ReadBytes(e);
		if (BigEndian(e)) Array.Reverse(bytes);
		return bytes.Length == 4 ? BitConverter.ToSingle(bytes) : BitConverter.ToDouble(bytes);
	}

	private string ReadString(XElement e)
	{
		if (Kind(e) == "StringReg") { var bytes = ReadBytes(e); var end = Array.IndexOf(bytes, (byte)0); return Encoding.ASCII.GetString(bytes, 0, end < 0 ? bytes.Length : end).Trim(); }
		if (Kind(e) == "String") return Text(e, "pValue") is { } p ? ReadString(Node(p)) : _literals.TryGetValue(Name(e), out var l) ? l : Text(e, "Value") ?? "";
		return Convert.ToString(ReadNode(e), CultureInfo.InvariantCulture)!;
	}

	// --- writing --------------------------------------------------------------------------------------------------------

	/// <summary>Writes a number to a node (an enumeration by its value).</summary>
	public void Write(string name, double value) { lock (_lock) WriteNode(Node(name), value); }

	private void WriteNode(XElement e, double value)
	{
		switch (Kind(e))
		{
			case "Integer": case "Float": case "Boolean": case "Enumeration": case "Command":
				if (Text(e, "pValue") is { } target) WriteNode(Node(target), value);
				else _literals[Name(e)] = value.ToString("R", CultureInfo.InvariantCulture);
				break;
			case "IntReg": case "MaskedIntReg": WriteInteger(e, value); break;
			case "FloatReg":
			{
				var length = Length(e);
				var bytes = length == 4 ? BitConverter.GetBytes((float)value) : BitConverter.GetBytes(value);
				if (BigEndian(e)) Array.Reverse(bytes);
				_port.Write(Address(e), bytes);
				break;
			}
			case "Converter": case "IntConverter":
			{
				var raw = Formula.Evaluate(Text(e, "FormulaTo") ?? "FROM", Variables(e, ("FROM", value)));
				WriteNode(Node(Text(e, "pValue") ?? throw new FormatException($"{Name(e)} has no pValue")), raw);
				break;
			}
			default: throw new NotSupportedException($"The feature {Name(e)} ({Kind(e)}) cannot be written");
		}
	}

	private void WriteInteger(XElement e, double value)
	{
		var length = Length(e);
		var big = BigEndian(e);
		var integer = value < 0 ? unchecked((ulong)(long)Math.Round(value)) : (ulong)Math.Round(value);
		if (Kind(e) == "MaskedIntReg")
		{
			var (shift, width) = Mask(e, length);
			var mask = (width >= 64 ? ulong.MaxValue : (1UL << width) - 1) << shift;
			var current = ToUnsigned(ReadBytes(e), big);
			integer = (current & ~mask) | ((integer << shift) & mask);
		}
		_port.Write(Address(e), FromUnsigned(integer, length, big));
	}

	/// <summary>Sets a feature as a client gives it (a number, a bool, the name of an enumeration entry, a text).</summary>
	public void Set(string name, JsonElement value)
	{
		lock (_lock)
		{
			var e = Node(name);
			if (!Writable(e)) throw new InvalidOperationException($"The feature {name} cannot be changed now (it is read-only, or locked by another setting)");
			switch (Kind(e))
			{
				case "Enumeration":
				{
					var entry = value.ValueKind == JsonValueKind.String
						? Children(e, "EnumEntry").FirstOrDefault(x => x.Attribute("Name")!.Value == value.GetString())
						: Children(e, "EnumEntry").FirstOrDefault(x => Number(Text(x, "Value")!) == value.GetDouble());
					if (entry is null) throw new ArgumentException($"'{value}' is not one of: {string.Join(", ", Choices(e))}");
					WriteNode(e, Number(Text(entry, "Value")!));
					break;
				}
				case "Boolean":
					var on = value.ValueKind == JsonValueKind.True || value.ValueKind == JsonValueKind.Number && value.GetDouble() != 0;
					var off = value.ValueKind == JsonValueKind.False || value.ValueKind == JsonValueKind.Number && value.GetDouble() == 0;
					WriteNode(e, on ? Number(Text(e, "OnValue") ?? "1") : off ? Number(Text(e, "OffValue") ?? "0") : throw new ArgumentException("A boolean feature takes true or false"));
					break;
				case "Command":
					Execute(name);
					break;
				case "StringReg": case "String":
					WriteString(e, value.GetString() ?? "");
					break;
				default:
				{
					// true and false are 1 and 0 (the standard's TLParamsLocked is an integer, some descriptions make it a boolean)
					var wanted = value.ValueKind switch { JsonValueKind.String => Number(value.GetString()!), JsonValueKind.True => 1, JsonValueKind.False => 0, _ => value.GetDouble() };
					var (min, max, inc) = Limits(e);
					if (wanted < min || wanted > max) throw new ArgumentException($"{name} must be between {min} and {max}");
					if (Kind(e) is "Integer" or "IntReg" or "MaskedIntReg" or "IntSwissKnife" or "IntConverter")
					{
						if (wanted != Math.Round(wanted)) throw new ArgumentException($"{name} must be a whole number");
						if (inc > 1 && !double.IsInfinity(min) && (wanted - min) % inc != 0) throw new ArgumentException($"{name} must be {min} plus a multiple of {inc}");
					}
					WriteNode(e, wanted);
					break;
				}
			}
		}
	}

	private void WriteString(XElement e, string text)
	{
		if (Kind(e) == "String" && Text(e, "pValue") is { } p) { WriteString(Node(p), text); return; }
		if (Kind(e) == "String") { _literals[Name(e)] = text; return; }
		var bytes = new byte[Length(e)];
		Encoding.ASCII.GetBytes(text, 0, Math.Min(text.Length, bytes.Length), bytes, 0);
		_port.Write(Address(e), bytes);
	}

	/// <summary>Runs a command feature (writes its command value and, where the camera reports it, waits until it is done).</summary>
	public void Execute(string name)
	{
		lock (_lock)
		{
			var e = Node(name);
			if (Kind(e) != "Command") throw new ArgumentException($"{name} is not a command");
			WriteNode(e, Number(Text(e, "CommandValue") ?? "1"));
		}
	}

	// --- access, limits, description ------------------------------------------------------------------------------------------

	private bool Flag(XElement e, string literal, string reference, bool whenMissing)
	{
		if (Text(e, reference) is { } p) return ReadNode(Node(p)) != 0;
		if (Text(e, literal) is { } l) return Number(l) != 0;
		return whenMissing;
	}

	private bool Available(XElement e)
	{
		try { return Flag(e, "IsImplemented", "pIsImplemented", true) && Flag(e, "IsAvailable", "pIsAvailable", true); }
		catch { return false; }
	}

	/// <summary>"rw", "r", "w" or "none".</summary>
	private string AccessOf(XElement e)
	{
		if (!Available(e)) return "none";
		var imposed = Text(e, "ImposedAccessMode") ?? Text(e, "AccessMode") ?? (Kind(e) is "SwissKnife" or "IntSwissKnife" ? "RO" : "RW");
		var mode = imposed switch { "RO" => "r", "WO" => "w", _ => "rw" };
		if (Text(e, "pValue") is { } p && _nodes.TryGetValue(p, out var target) && Kind(target) != "Command")
		{
			var inner = AccessOf(target);
			mode = inner == "none" ? "none" : mode.Intersect(inner).Aggregate("", (a, c) => a + c);
			if (mode == "") mode = "none";
		}
		if (Kind(e) is "SwissKnife" or "IntSwissKnife") mode = "r";
		if (mode.Contains('w') && (Text(e, "pIsLocked") is { } l && ReadNode(Node(l)) != 0)) mode = mode.Replace("w", "");
		return mode == "" ? "none" : mode;
	}

	private bool Writable(XElement e) => AccessOf(e).Contains('w');

	private (double Min, double Max, double Inc) Limits(XElement e)
	{
		double min = double.NegativeInfinity, max = double.PositiveInfinity, inc = 0;
		var target = Text(e, "pValue") is { } p && _nodes.TryGetValue(p, out var t) ? t : null;
		if (target is not null && Kind(target) is not ("Enumeration" or "Boolean" or "Command"))
			(min, max, inc) = Limits(target);
		// A limit whose formula cannot be evaluated (a syntax or a variable this engine does not know) is no limit: the camera checks its own, and refusing every
		// change because of it would make the feature unusable. `FormulaProblems` lists such formulas when the camera opens.
		double Limit(string pName, double fallback) { try { return ReadNode(Node(pName)); } catch (FormatException) { return fallback; } }
		if (Text(e, "Min") is { } a) min = Number(a); else if (Text(e, "pMin") is { } pa) min = Limit(pa, double.NegativeInfinity);
		if (Text(e, "Max") is { } b) max = Number(b); else if (Text(e, "pMax") is { } pb) max = Limit(pb, double.PositiveInfinity);
		if (Text(e, "Inc") is { } c) inc = Number(c); else if (Text(e, "pInc") is { } pc) inc = Limit(pc, 0);
		if (Kind(e) is "IntReg" or "MaskedIntReg" && double.IsInfinity(min) && Text(e, "Length") is { } len && Number(len) < 8 && Kind(e) == "IntReg")
		{
			var bits = (int)Number(len) * 8;
			if (Text(e, "Sign") == "Signed") (min, max) = (-Math.Pow(2, bits - 1), Math.Pow(2, bits - 1) - 1);
			else (min, max) = (0, Math.Pow(2, bits) - 1);
		}
		return (min, max, inc);
	}

	private List<string> Choices(XElement e) => Children(e, "EnumEntry")
		.Where(x => Flag(x, "IsImplemented", "pIsImplemented", true) && Flag(x, "IsAvailable", "pIsAvailable", true)).Select(x => x.Attribute("Name")!.Value).ToList();

	private static string TypeOf(XElement e) => Kind(e) switch
	{
		"Integer" or "IntReg" or "MaskedIntReg" or "IntSwissKnife" or "IntConverter" => "int",
		"Float" or "FloatReg" or "SwissKnife" or "Converter" => "float",
		"Boolean" => "bool", "Enumeration" => "enum", "Command" => "command", _ => "string",
	};

	/// <summary>The value of a feature as a client sees it: a number, a bool, the name of the chosen entry, or a text.</summary>
	public object? Get(string name)
	{
		lock (_lock)
		{
			var e = Node(name);
			return TypeOf(e) switch
			{
				"int" => (object)(long)ReadNode(e),
				"float" => ReadNode(e),
				"bool" => ReadNode(e) == Number(Text(e, "OnValue") ?? "1"),
				"enum" => EnumName(e),
				"command" => null,
				_ => ReadString(e),
			};
		}
	}

	private string EnumName(XElement e)
	{
		var value = ReadNode(e);
		return Children(e, "EnumEntry").FirstOrDefault(x => Number(Text(x, "Value")!) == value)?.Attribute("Name")!.Value ?? value.ToString(CultureInfo.InvariantCulture);
	}

	public FeatureInfo Describe(string name)
	{
		lock (_lock)
		{
			var e = Node(name);
			var type = TypeOf(e);
			var access = AccessOf(e);
			object? value = null;
			if (access.Contains('r'))
			{
				try { value = Get(name); } catch { access = "none"; }
			}
			(double Min, double Max, double Inc) limits = (double.NegativeInfinity, double.PositiveInfinity, 0);
			if (type is "int" or "float") { try { limits = Limits(e); } catch { } }
			return new FeatureInfo
			{
				Name = name, Type = type, Access = access, Value = value,
				Min = double.IsInfinity(limits.Min) ? null : limits.Min, Max = double.IsInfinity(limits.Max) ? null : limits.Max, Increment = limits.Inc > 0 ? limits.Inc : null,
				Unit = Text(e, "Unit"), Choices = type == "enum" ? Choices(e) : null,
				Category = _categoryOf.GetValueOrDefault(name), Description = Text(e, "ToolTip") ?? Text(e, "Description"),
			};
		}
	}

	/// <summary>All features that the camera shows in its tree (reachable from the Root category), except the invisible ones.</summary>
	public IReadOnlyList<FeatureInfo> List()
	{
		var names = new List<string>();
		var seen = new HashSet<string>();
		void Walk(string category)
		{
			if (!_nodes.TryGetValue(category, out var c)) return;
			foreach (var f in Children(c, "pFeature").Select(x => x.Value.Trim()))
			{
				if (!seen.Add(f) || !_nodes.TryGetValue(f, out var node)) continue;
				if (Kind(node) == "Category") Walk(f);
				else if (ValueKinds.Contains(Kind(node)) && Text(node, "Visibility") != "Invisible") names.Add(f);
			}
		}
		Walk("Root");
		return names.Select(Describe).ToList();
	}
}
