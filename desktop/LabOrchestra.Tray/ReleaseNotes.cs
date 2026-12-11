using System.Text.RegularExpressions;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Documents;
using Avalonia.Media;

namespace LabOrchestra.Tray;

/// <summary>Release notes are Markdown (the same file is the GitHub release text). Shown as text runs, never as markup that does anything:
/// headings (#), list items (- or *), paragraphs, **bold** and `code`; anything else stays as it is written. The dashboard reads them the
/// same way (client/src/notes.ts).</summary>
public static partial class ReleaseNotes
{
	public enum Kind { Heading, Item, Paragraph }

	public sealed record Span(string Text, bool Bold = false, bool Code = false);

	public sealed record Block(Kind Kind, List<Span> Spans);

	public static List<Block> Parse(string text)
	{
		var blocks = new List<Block>();
		var paragraph = new List<string>();
		void Flush()
		{
			if (paragraph.Count > 0) blocks.Add(new(Kind.Paragraph, Spans(string.Join(' ', paragraph))));
			paragraph.Clear();
		}
		foreach (var raw in text.Replace("\r\n", "\n").Replace('\r', '\n').Split('\n'))
		{
			var line = raw.Trim();
			if (line.Length == 0) Flush();
			else if (HeadingLine().Match(line) is { Success: true } heading)
			{
				Flush();
				blocks.Add(new(Kind.Heading, Spans(heading.Groups[1].Value)));
			}
			else if (ItemLine().Match(line) is { Success: true } item)
			{
				Flush();
				blocks.Add(new(Kind.Item, Spans(item.Groups[1].Value)));
			}
			else if (raw.Length > 0 && char.IsWhiteSpace(raw[0]) && paragraph.Count == 0 && blocks.Count > 0 && blocks[^1].Kind == Kind.Item)
				blocks[^1].Spans.AddRange(Spans(" " + line)); // an indented line continues the item above it
			else paragraph.Add(line);
		}
		Flush();
		return blocks;
	}

	/// <summary>**bold** and `code` within a line; an unmatched marker is plain text.</summary>
	public static List<Span> Spans(string line)
	{
		var spans = new List<Span>();
		var at = 0;
		foreach (Match m in Inline().Matches(line))
		{
			if (m.Index > at) spans.Add(new(line[at..m.Index]));
			spans.Add(m.Groups[1].Success ? new(m.Groups[1].Value, Bold: true) : new(m.Groups[2].Value, Code: true));
			at = m.Index + m.Length;
		}
		if (at < line.Length) spans.Add(new(line[at..]));
		return spans;
	}

	/// <summary>The notes as a column of selectable text blocks.</summary>
	public static Control View(string notes)
	{
		var column = new StackPanel { Spacing = 4 };
		var first = true;
		foreach (var block in Parse(notes))
		{
			var text = new SelectableTextBlock { FontSize = 13, TextWrapping = TextWrapping.Wrap, LineHeight = 19 };
			foreach (var span in block.Spans)
				text.Inlines!.Add(span.Code
					? new Run(span.Text) { FontFamily = new FontFamily("Cascadia Mono, Consolas, Menlo, monospace"), FontSize = 12 }
					: span.Bold ? new Run(span.Text) { FontWeight = FontWeight.SemiBold } : new Run(span.Text)); // a plain run takes the block's weight (a heading's)
			switch (block.Kind)
			{
				case Kind.Heading:
					text.FontWeight = FontWeight.SemiBold;
					text.FontSize = 14;
					text.Margin = new Thickness(0, first ? 0 : 8, 0, 0);
					column.Children.Add(text);
					break;
				case Kind.Item:
					var row = new Grid { ColumnDefinitions = new ColumnDefinitions("14,*") };
					row.Children.Add(new TextBlock { Text = "•", FontSize = 13, LineHeight = 19 });
					Grid.SetColumn(text, 1);
					row.Children.Add(text);
					column.Children.Add(row);
					break;
				default:
					column.Children.Add(text);
					break;
			}
			first = false;
		}
		if (column.Children.Count == 0) column.Children.Add(new SelectableTextBlock { Text = notes, FontSize = 13, TextWrapping = TextWrapping.Wrap });
		return column;
	}

	[GeneratedRegex(@"^#{1,6}\s+(.*)$")]
	private static partial Regex HeadingLine();

	[GeneratedRegex(@"^[-*]\s+(.*)$")]
	private static partial Regex ItemLine();

	[GeneratedRegex(@"\*\*(.+?)\*\*|`([^`]+)`")]
	private static partial Regex Inline();
}
