using System.Runtime.InteropServices;

namespace LabOrchestra.Tray;

/// <summary>On macOS the app lives in the menu bar only ("accessory"). The windows of such an app belong to no stage and to no space: Stage
/// Manager leaves them on the screen whatever the user switches to. So while a window is open the app is a normal one, with a Dock icon, and goes
/// back afterwards. Avalonia can only set this at the start.</summary>
internal static class MacPresence
{
	private const nint Regular = 0, Accessory = 1;
	private const string ObjC = "/usr/lib/libobjc.A.dylib";

	[DllImport(ObjC)] private static extern IntPtr objc_getClass(string name);
	[DllImport(ObjC)] private static extern IntPtr sel_registerName(string name);
	[DllImport(ObjC, EntryPoint = "objc_msgSend")] private static extern IntPtr Send(IntPtr receiver, IntPtr selector);
	[DllImport(ObjC, EntryPoint = "objc_msgSend")] private static extern void Send(IntPtr receiver, IntPtr selector, nint argument);
	[DllImport(ObjC, EntryPoint = "objc_msgSend")] private static extern void Send(IntPtr receiver, IntPtr selector, [MarshalAs(UnmanagedType.I1)] bool argument);

	private static IntPtr Application => Send(objc_getClass("NSApplication"), sel_registerName("sharedApplication"));

	/// <summary>True while the app is a normal one; null where the question does not arise.</summary>
	public static bool? IsNormalApp => OperatingSystem.IsMacOS() ? Send(Application, sel_registerName("activationPolicy")) == Regular : null;

	/// <summary>Before a window is shown (true) and after the last one is closed (false).</summary>
	public static void WindowOpen(bool open)
	{
		if (!OperatingSystem.IsMacOS()) return;
		Send(Application, sel_registerName("setActivationPolicy:"), open ? Regular : Accessory);
		if (open) Send(Application, sel_registerName("activateIgnoringOtherApps:"), true); // else the window may open behind the others
	}
}
