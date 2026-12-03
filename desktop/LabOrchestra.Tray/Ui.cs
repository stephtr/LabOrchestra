using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Shapes;
using Avalonia.Input;
using Avalonia.Input.Platform;
using LabOrchestra.Tray.Core;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Platform;
using Avalonia.Styling;
using Avalonia.Themes.Fluent;

namespace LabOrchestra.Tray;

/// <summary>The look of the app's windows: the colours of the dashboard (client/src/styles.css), cards, and a translucent window where the
/// system has one (vibrancy on macOS, Mica on Windows 11).</summary>
public static class Ui
{
	/// <summary>(light, dark). "Card" and "Tint" are see-through, so that they work on the translucent window and on the solid one.</summary>
	private static readonly (string Key, string Light, string Dark)[] Colors =
	[
		("LoGround", "#F1F3F5", "#13181F"),
		("LoTint", "#D4F1F3F5", "#D113181F"), // mostly opaque: text must stay readable whatever lies behind the window
		("LoCard", "#CCFFFFFF", "#12FFFFFF"),
		("LoCardLine", "#14000000", "#1AFFFFFF"),
		("LoInk", "#14181D", "#E8EBEF"),
		("LoMuted", "#56606C", "#A5AFBB"),
		("LoAccent", "#0F6B50", "#34B48A"),
		("LoOnAccent", "#FFFFFF", "#06120E"),
		("LoWarn", "#A15C00", "#F0B04A"),
		("LoBad", "#C02626", "#FF7B72"),
	];

	public static void Install(Application app)
	{
		var theme = new FluentTheme();
		theme.Palettes[ThemeVariant.Light] = new ColorPaletteResources { Accent = Color.Parse("#0F6B50") };
		theme.Palettes[ThemeVariant.Dark] = new ColorPaletteResources { Accent = Color.Parse("#34B48A") };
		app.Styles.Add(theme);
		var resources = new ResourceDictionary();
		foreach (var variant in new[] { ThemeVariant.Light, ThemeVariant.Dark })
		{
			var set = new ResourceDictionary();
			foreach (var (key, light, dark) in Colors) set[key] = new SolidColorBrush(Color.Parse(variant == ThemeVariant.Light ? light : dark));
			// the primary button: the accent, with text that can be read on it in both themes
			foreach (var state in new[] { "", "PointerOver", "Pressed" })
				set[$"AccentButtonForeground{state}"] = new SolidColorBrush(Color.Parse(variant == ThemeVariant.Light ? "#FFFFFF" : "#06120E"));
			// quiet secondary buttons and inputs: a light fill and a hairline, so that the one primary button stands out
			var isLight = variant == ThemeVariant.Light;
			void Brush(string key, string onLight, string onDark) => set[key] = new SolidColorBrush(Color.Parse(isLight ? onLight : onDark));
			Brush("ButtonBackground", "#FFFFFFFF", "#17FFFFFF");
			Brush("ButtonBackgroundPointerOver", "#FFEDF0F3", "#24FFFFFF");
			Brush("ButtonBackgroundPressed", "#FFE2E6EA", "#12FFFFFF");
			foreach (var state in new[] { "", "PointerOver", "Pressed" })
			{
				Brush($"ButtonBorderBrush{state}", "#24000000", "#1FFFFFFF");
				Brush($"ButtonForeground{state}", "#14181D", "#E8EBEF");
			}
			Brush("TextControlBorderBrush", "#2E000000", "#29FFFFFF");
			Brush("TextControlBorderBrushPointerOver", "#52000000", "#4DFFFFFF");
			Brush("TextControlBackground", "#FFFFFFFF", "#40000000");
			Brush("TextControlBackgroundPointerOver", "#FFFFFFFF", "#4D000000");
			Brush("TextControlBackgroundFocused", "#FFFFFFFF", "#66000000");
			resources.ThemeDictionaries[variant] = set;
		}
		app.Resources.MergedDictionaries.Add(resources);
		resources["ControlCornerRadius"] = new CornerRadius(6);
		resources["ButtonBorderThemeThickness"] = new Thickness(1);
	}

	public static T Paint<T>(this T control, AvaloniaProperty property, string key) where T : Control
	{
		control.Bind(property, control.GetResourceObservable(key));
		return control;
	}

	public static TextBlock Text(string text, double size = 13, string color = "LoInk", FontWeight? weight = null) =>
		new TextBlock { Text = text, FontSize = size, FontWeight = weight ?? FontWeight.Normal, TextWrapping = TextWrapping.Wrap, LineHeight = Math.Round(size * 1.4) }.Paint(TextBlock.ForegroundProperty, color);

	public static Image Logo(double size) => new()
	{
		Source = new Bitmap(AssetLoader.Open(new Uri("avares://LabOrchestra/Assets/icon-256.png"))), Width = size, Height = size, VerticalAlignment = VerticalAlignment.Top,
	};

	/// <summary>A group of rows that belong together, with thin lines between them.</summary>
	public static Border Card(params Control[] rows)
	{
		var stack = new StackPanel();
		for (var i = 0; i < rows.Length; i++)
		{
			if (i > 0) stack.Children.Add(new Rectangle { Height = 1, Margin = new Thickness(16, 0) }.Paint(Shape.FillProperty, "LoCardLine"));
			stack.Children.Add(new Border { Padding = new Thickness(16, 14), Child = rows[i] });
		}
		return new Border { CornerRadius = new CornerRadius(10), BorderThickness = new Thickness(1), Child = stack }
			.Paint(Border.BackgroundProperty, "LoCard").Paint(Border.BorderBrushProperty, "LoCardLine");
	}

	public static Button Primary(string text) => new() { Content = text, Classes = { "accent" }, MinWidth = 150, HorizontalContentAlignment = HorizontalAlignment.Center, Padding = new Thickness(16, 7) };
	public static Button Secondary(string text) => new() { Content = text, MinWidth = 90, HorizontalContentAlignment = HorizontalAlignment.Center, Padding = new Thickness(14, 7) };

	/// <summary>Sets up a window and puts the content into it: translucent where the system can, else the ground colour; on macOS the content
	/// reaches under the title bar.</summary>
	public static void Dress(Window window, Control content)
	{
		window.CanResize = false;
		window.WindowStartupLocation = WindowStartupLocation.CenterScreen;
		window.TransparencyLevelHint = [WindowTransparencyLevel.Mica, WindowTransparencyLevel.AcrylicBlur, WindowTransparencyLevel.None];
		var mac = OperatingSystem.IsMacOS();
		if (mac) window.ExtendClientAreaToDecorationsHint = true;
		var surface = new Border { Child = content, Padding = new Thickness(0, mac ? 28 : 0, 0, 0) };
		void Fill()
		{
			// see-through only if the window really got a blurred backdrop: a tint over it keeps the text readable
			var translucent = window.ActualTransparencyLevel != WindowTransparencyLevel.None;
			if (translucent) window.Background = Brushes.Transparent;
			else window.Paint(Window.BackgroundProperty, "LoGround");
			surface.Paint(Border.BackgroundProperty, translucent ? "LoTint" : "LoGround");
		}
		window.Opened += (_, _) => Fill();
		// the content covers the title bar (macOS), which would leave nothing to move the window with: every place that is not a control moves it.
		// Controls take their own clicks, so these never arrive here.
		surface.PointerPressed += (_, e) =>
		{
			if (e.GetCurrentPoint(surface).Properties.IsLeftButtonPressed) window.BeginMoveDrag(e);
		};
		Fill();
		window.Content = surface;
	}

	/// <summary>Puts text on the clipboard; false (and a line in tray.log) when it did not work, never an exception: a click handler that
	/// throws ends the app. On Windows the plain Win32 calls are used (<see cref="WindowsClipboard"/>): Avalonia's clipboard goes through
	/// COM/OLE there, which crashed the trimmed release every time.</summary>
	public static async Task<bool> CopyAsync(Avalonia.Input.Platform.IClipboard? clipboard, string text)
	{
		try
		{
			if (OperatingSystem.IsWindows()) return WindowsClipboard.SetText(text);
			if (clipboard is null) return false;
			await clipboard.SetTextAsync(text);
			return true;
		}
		catch (Exception e)
		{
			TrayLog.Error("Copying to the clipboard failed", e);
			return false;
		}
	}
}
