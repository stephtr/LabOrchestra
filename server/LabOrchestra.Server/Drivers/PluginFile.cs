using System.Reflection.Metadata;
using System.Reflection.PortableExecutable;
using LabOrchestra.Sdk;

namespace LabOrchestra.Server.Drivers;

/// <summary>What a plugin's file says about itself, read <b>without loading it</b>: the SDK it was built against and the drivers in it. So
/// a plugin that does not fit this server is refused with its reason, and a device that needs it can say why it does not work.</summary>
public sealed record PluginFile(bool IsNative, Version? Sdk, IReadOnlyList<string> Drivers, string? Damaged = null)
{
	/// <summary>The version of the SDK that this server has. It is the SDK's own, not LabOrchestra's: within a major version it only gains
	/// things, so that plugins keep working; a new major version may break them, and they have to be rebuilt.</summary>
	public static Version ServerSdk { get; } = typeof(Device).Assembly.GetName().Version!;

	private static readonly string SdkName = typeof(Device).Assembly.GetName().Name!;

	/// <summary>A file that cannot be read this way is not a library at all: <see cref="Damaged"/> says why.</summary>
	public static PluginFile Read(string file)
	{
		try
		{
			using var image = new PEReader(File.OpenRead(file));
			if (!image.HasMetadata) return new(true, null, []); // a Windows library that is not .NET code, such as pffft.dll
			var reader = image.GetMetadataReader();
			var sdk = reader.AssemblyReferences.Select(reader.GetAssemblyReference).Where(r => reader.GetString(r.Name) == SdkName).Select(r => r.Version).FirstOrDefault();
			return new(false, sdk, sdk is null ? [] : DriverNames(reader).ToList());
		}
		catch (Exception e) when (e is BadImageFormatException or IOException or UnauthorizedAccessException or InvalidOperationException) { return new(false, null, [], $"it is not a readable library ({e.Message})"); }
	}

	private static IEnumerable<string> DriverNames(MetadataReader reader)
	{
		foreach (var handle in reader.TypeDefinitions)
			foreach (var attribute in reader.GetTypeDefinition(handle).GetCustomAttributes().Select(reader.GetCustomAttribute))
			{
				if (attribute.Constructor.Kind != HandleKind.MemberReference) continue;
				var parent = reader.GetMemberReference((MemberReferenceHandle)attribute.Constructor).Parent;
				if (parent.Kind != HandleKind.TypeReference) continue;
				var type = reader.GetTypeReference((TypeReferenceHandle)parent);
				if (reader.GetString(type.Name) != nameof(DriverAttribute) || reader.GetString(type.Namespace) != typeof(DriverAttribute).Namespace) continue;
				var value = reader.GetBlobReader(attribute.Value);
				if (value.ReadUInt16() == 1 && value.ReadSerializedString() is { } name) yield return name; // the first argument: the driver's name
			}
	}

	/// <summary>Why a plugin built against the SDK <paramref name="needs"/> cannot be used by a server with <paramref name="has"/>, or null.</summary>
	public static string? WhyNot(Version needs, Version has) =>
		needs.Major < has.Major ? $"was built for SDK {needs.Major}.x, and this LabOrchestra has SDK {has.ToString(2)}: it does not work until it is rebuilt for SDK {has.Major}"
		: needs.Major > has.Major || needs.Minor > has.Minor ? $"needs SDK {needs.ToString(2)} or a newer {needs.Major}.x, and this LabOrchestra has SDK {has.ToString(2)}: it does not work until LabOrchestra is updated"
		: null;
}
