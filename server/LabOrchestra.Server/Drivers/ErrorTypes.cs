namespace LabOrchestra.Server.Drivers;

/// <summary>The names errors go to callers under. A caller sees the Python names whatever language the device is written in, so that a script's
/// <c>except TimeoutError</c> catches a C# device's <see cref="TimeoutException"/> as it catches a Python device's TimeoutError
/// (the Python client turns these names into exceptions that derive from the built-in ones, <c>laborchestra/errors.py</c>).</summary>
public static class ErrorTypes
{
	/// <summary>The Python name of an exception; one without a close equivalent is a RuntimeError (its .NET name goes into the message,
	/// <see cref="Message"/>).</summary>
	public static string Of(Exception e) => e switch
	{
		ArgumentException or FormatException => "ValueError",
		TimeoutException => "TimeoutError",
		LabOrchestra.Sdk.ConnectionLostException or System.Net.Sockets.SocketException or System.Net.Http.HttpRequestException => "ConnectionError",
		FileNotFoundException or DirectoryNotFoundException => "FileNotFoundError",
		UnauthorizedAccessException => "PermissionError",
		IOException => "OSError",
		OperationCanceledException => "InterruptedError",
		KeyNotFoundException => "KeyError",
		IndexOutOfRangeException => "IndexError",
		NotSupportedException or NotImplementedException => "NotImplementedError",
		_ => "RuntimeError",
	};

	/// <summary>The message a caller sees: the exception's own, and for one mapped to RuntimeError without being an InvalidOperationException
	/// (a NullReferenceException, a vendor's own exception) also its .NET name, which says more than "RuntimeError".</summary>
	public static string Message(Exception e) =>
		Of(e) == "RuntimeError" && e is not InvalidOperationException ? $"{e.GetType().Name}: {e.Message}" : e.Message;

	/// <summary>An exception that says "the link to the instrument is gone", not "the driver is wrong": the device goes offline and connects again.</summary>
	public static bool IsConnectionLoss(Exception e) =>
		e is LabOrchestra.Sdk.ConnectionLostException or TimeoutException or IOException or System.Net.Sockets.SocketException or System.Net.Http.HttpRequestException;
}
