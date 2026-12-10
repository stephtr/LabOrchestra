using System.Globalization;

namespace LabOrchestra.Plugins.GenTL.GenApi;

/// <summary>The formulas of GenICam's SwissKnife and Converter nodes: C-like expressions on numbers (<c>(A + B) * 2 ** 3</c>, <c>X &gt; 0 ? X : -X</c>, <c>SQRT(X)</c>;
/// equality is <c>=</c> as in the standard, <c>==</c> is taken too),
/// with variables that are resolved by name. Integers and floats are one type here (double), which holds every 53 bit integer exactly; bit operations work on 64 bit integers.</summary>
internal sealed class Formula
{
	private readonly string _text;
	private readonly Func<string, double> _variable;
	private int _pos;

	private Formula(string text, Func<string, double> variable) => (_text, _variable) = (text, variable);

	public static double Evaluate(string text, Func<string, double> variable)
	{
		var f = new Formula(text, variable);
		var v = f.Ternary();
		f.Skip();
		if (f._pos < text.Length) throw new FormatException($"Unexpected '{text[f._pos]}' in the formula '{text}'");
		return v;
	}

	private void Skip() { while (_pos < _text.Length && char.IsWhiteSpace(_text[_pos])) _pos++; }

	private bool Take(string op)
	{
		Skip();
		if (string.CompareOrdinal(_text, _pos, op, 0, op.Length) != 0) return false;
		_pos += op.Length;
		return true;
	}

	/// <summary>Takes an operator that is not the start of a longer one (a '&amp;' that is not '&amp;&amp;', a '*' that is not '**').</summary>
	private bool TakeSingle(char op, params char[] notFollowedBy)
	{
		Skip();
		if (_pos >= _text.Length || _text[_pos] != op) return false;
		if (_pos + 1 < _text.Length && notFollowedBy.Contains(_text[_pos + 1])) return false;
		_pos++;
		return true;
	}

	private double Ternary()
	{
		var condition = LogicalOr();
		if (!TakeSingle('?')) return condition;
		var yes = Ternary();
		if (!Take(":")) throw new FormatException($"':' expected in the formula '{_text}'");
		var no = Ternary();
		return condition != 0 ? yes : no;
	}

	private double LogicalOr() { var v = LogicalAnd(); while (Take("||")) { var r = LogicalAnd(); v = v != 0 || r != 0 ? 1 : 0; } return v; }
	private double LogicalAnd() { var v = BitOr(); while (Take("&&")) { var r = BitOr(); v = v != 0 && r != 0 ? 1 : 0; } return v; }
	private double BitOr() { var v = BitXor(); while (TakeSingle('|', '|')) v = (long)v | (long)BitXor(); return v; }
	private double BitXor() { var v = BitAnd(); while (TakeSingle('^')) v = (long)v ^ (long)BitAnd(); return v; }
	private double BitAnd() { var v = Equality(); while (TakeSingle('&', '&')) v = (long)v & (long)Equality(); return v; }

	private double Equality()
	{
		var v = Relational();
		while (true)
		{
			if (Take("==") || TakeSingle('=')) v = v == Relational() ? 1 : 0; // GenICam writes equality as '=' (SEQMODE=1), C as '=='
			else if (Take("!=") || Take("<>")) v = v != Relational() ? 1 : 0;
			else return v;
		}
	}

	private double Relational()
	{
		var v = Shift();
		while (true)
		{
			if (Take("<=")) v = v <= Shift() ? 1 : 0;
			else if (Take(">=")) v = v >= Shift() ? 1 : 0;
			else if (TakeSingle('<', '<', '>')) v = v < Shift() ? 1 : 0;
			else if (TakeSingle('>', '>')) v = v > Shift() ? 1 : 0;
			else return v;
		}
	}

	private double Shift()
	{
		var v = Additive();
		while (true)
		{
			if (Take("<<")) v = (long)v << (int)Additive();
			else if (Take(">>")) v = (long)v >> (int)Additive();
			else return v;
		}
	}

	private double Additive()
	{
		var v = Multiplicative();
		while (true)
		{
			if (TakeSingle('+')) v += Multiplicative();
			else if (TakeSingle('-')) v -= Multiplicative();
			else return v;
		}
	}

	private double Multiplicative()
	{
		var v = Power();
		while (true)
		{
			if (TakeSingle('*', '*')) v *= Power();
			else if (TakeSingle('/')) v /= Power();
			else if (TakeSingle('%')) v %= Power();
			else return v;
		}
	}

	private double Power()
	{
		var v = Unary();
		return Take("**") ? Math.Pow(v, Power()) : v; // right associative
	}

	private double Unary()
	{
		if (TakeSingle('-')) return -Unary();
		if (TakeSingle('+')) return Unary();
		if (TakeSingle('!', '=')) return Unary() == 0 ? 1 : 0;
		if (TakeSingle('~')) return ~(long)Unary();
		return Primary();
	}

	private double Primary()
	{
		Skip();
		if (_pos >= _text.Length) throw new FormatException($"The formula '{_text}' ends too early");
		if (Take("(")) { var inner = Ternary(); if (!Take(")")) throw new FormatException($"')' expected in the formula '{_text}'"); return inner; }
		var c = _text[_pos];
		if (char.IsDigit(c) || c == '.')
		{
			var start = _pos;
			if (c == '0' && _pos + 1 < _text.Length && (_text[_pos + 1] is 'x' or 'X'))
			{
				_pos += 2;
				while (_pos < _text.Length && Uri.IsHexDigit(_text[_pos])) _pos++;
				return Convert.ToInt64(_text[(start + 2).._pos], 16);
			}
			while (_pos < _text.Length && (char.IsDigit(_text[_pos]) || _text[_pos] == '.')) _pos++;
			if (_pos < _text.Length && _text[_pos] is 'e' or 'E')
			{
				var save = _pos;
				_pos++;
				if (_pos < _text.Length && _text[_pos] is '+' or '-') _pos++;
				if (_pos < _text.Length && char.IsDigit(_text[_pos])) while (_pos < _text.Length && char.IsDigit(_text[_pos])) _pos++;
				else _pos = save;
			}
			return double.Parse(_text[start.._pos], CultureInfo.InvariantCulture);
		}
		if (char.IsLetter(c) || c == '_')
		{
			var start = _pos;
			while (_pos < _text.Length && (char.IsLetterOrDigit(_text[_pos]) || _text[_pos] == '_' || _text[_pos] == '.')) _pos++;
			var name = _text[start.._pos];
			if (Take("("))
			{
				var args = new List<double>();
				if (!Take(")"))
				{
					do args.Add(Ternary()); while (Take(","));
					if (!Take(")")) throw new FormatException($"')' expected in the formula '{_text}'");
				}
				return Function(name, args);
			}
			return name switch { "PI" => Math.PI, "E" => Math.E, _ => _variable(name) };
		}
		throw new FormatException($"Unexpected '{c}' in the formula '{_text}'");
	}

	private static double Function(string name, List<double> a) => name.ToUpperInvariant() switch
	{
		"SIN" => Math.Sin(a[0]), "COS" => Math.Cos(a[0]), "TAN" => Math.Tan(a[0]), "ASIN" => Math.Asin(a[0]), "ACOS" => Math.Acos(a[0]), "ATAN" => Math.Atan(a[0]),
		"ATAN2" => Math.Atan2(a[0], a[1]), "ABS" => Math.Abs(a[0]), "EXP" => Math.Exp(a[0]), "LN" => Math.Log(a[0]), "LG" => Math.Log10(a[0]), "SQRT" => Math.Sqrt(a[0]),
		"TRUNC" => Math.Truncate(a[0]), "FLOOR" => Math.Floor(a[0]), "CEIL" => Math.Ceiling(a[0]), "ROUND" => Math.Round(a[0], MidpointRounding.AwayFromZero),
		"NEG" => -a[0], "SGN" => Math.Sign(a[0]), "POW" => Math.Pow(a[0], a[1]),
		_ => throw new FormatException($"The formula function {name} is not supported"),
	};
}
