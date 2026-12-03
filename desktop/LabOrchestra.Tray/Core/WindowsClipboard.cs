using System.Runtime.InteropServices;

namespace LabOrchestra.Tray.Core;

/// <summary>Text onto the Windows clipboard with the plain Win32 calls (no COM, no OLE). The clipboard may be held by another program for
/// a moment, so opening it is tried a few times; nothing here throws for that, it returns false and says why in tray.log.</summary>
public static class WindowsClipboard
{
	private const uint CfUnicodeText = 13;
	private const uint GmemMoveable = 0x0002;

	public static bool SetText(string text)
	{
		if (!OperatingSystem.IsWindows()) return false;
		var opened = false;
		for (var attempt = 0; attempt < 10 && !opened; attempt++)
		{
			opened = OpenClipboard(IntPtr.Zero);
			if (!opened) Thread.Sleep(50);
		}
		if (!opened) { TrayLog.Error($"The clipboard could not be opened (Win32 error {Marshal.GetLastWin32Error()})"); return false; }
		try
		{
			if (!EmptyClipboard()) { TrayLog.Error($"The clipboard could not be emptied (Win32 error {Marshal.GetLastWin32Error()})"); return false; }
			var bytes = (text.Length + 1) * 2;
			var memory = GlobalAlloc(GmemMoveable, (UIntPtr)bytes);
			if (memory == IntPtr.Zero) { TrayLog.Error("No memory for the clipboard"); return false; }
			var target = GlobalLock(memory);
			if (target == IntPtr.Zero) { GlobalFree(memory); TrayLog.Error($"Clipboard memory could not be locked (Win32 error {Marshal.GetLastWin32Error()})"); return false; }
			try
			{
				var chars = (text + "\0").ToCharArray();
				Marshal.Copy(chars, 0, target, chars.Length);
			}
			finally { GlobalUnlock(memory); }
			if (SetClipboardData(CfUnicodeText, memory) == IntPtr.Zero)
			{
				GlobalFree(memory); // the clipboard owns the memory only when this succeeded
				TrayLog.Error($"The clipboard did not take the text (Win32 error {Marshal.GetLastWin32Error()})");
				return false;
			}
			return true;
		}
		finally { CloseClipboard(); }
	}

	[DllImport("user32.dll", SetLastError = true)] private static extern bool OpenClipboard(IntPtr owner);
	[DllImport("user32.dll", SetLastError = true)] private static extern bool CloseClipboard();
	[DllImport("user32.dll", SetLastError = true)] private static extern bool EmptyClipboard();
	[DllImport("user32.dll", SetLastError = true)] private static extern IntPtr SetClipboardData(uint format, IntPtr memory);
	[DllImport("kernel32.dll", SetLastError = true)] private static extern IntPtr GlobalAlloc(uint flags, UIntPtr bytes);
	[DllImport("kernel32.dll", SetLastError = true)] private static extern IntPtr GlobalLock(IntPtr memory);
	[DllImport("kernel32.dll", SetLastError = true)] private static extern bool GlobalUnlock(IntPtr memory);
	[DllImport("kernel32.dll", SetLastError = true)] private static extern IntPtr GlobalFree(IntPtr memory);
}
