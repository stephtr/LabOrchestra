using LabOrchestra.Server.Drivers;
using Microsoft.AspNetCore.SignalR;

namespace LabOrchestra.Server.Hubs;

/// <summary>What a failed hub call leaves behind. A refusal (a <see cref="HubException"/>: a wrong argument, a device that is not ready, a call the
/// caller's role may not make) is the caller's business: it goes back to the caller and into the log at DEBUG only, not as an ERROR with a stack
/// (which SignalR wrote for every one, so that the dashboard's log and <c>get_logs level=ERROR</c> filled up with users' mistakes). Anything else
/// is a fault of the server: logged as an ERROR here, and given to the caller with a type (as every error is) instead of SignalR's bare
/// "An unexpected error occurred".</summary>
public sealed class HubErrors(ILogger<HubErrors> log) : IHubFilter
{
	public async ValueTask<object?> InvokeMethodAsync(HubInvocationContext context, Func<HubInvocationContext, ValueTask<object?>> next)
	{
		try
		{
			return await next(context);
		}
		catch (HubException e)
		{
			log.LogDebug("{Method} by {Caller} refused: {Message}", context.HubMethodName, context.Context.UserIdentifier ?? context.Context.ConnectionId, e.Message);
			throw;
		}
		catch (OperationCanceledException) when (context.Context.ConnectionAborted.IsCancellationRequested)
		{
			throw; // the caller went away
		}
		catch (Exception e)
		{
			log.LogError(e, "{Method} failed: {Type}: {Message}", context.HubMethodName, e.GetType().Name, e.Message);
			throw new HubException(Errors.Json(ErrorTypes.Of(e), $"{ErrorTypes.Message(e)} (a fault of the server: its log has the details)"));
		}
	}
}
