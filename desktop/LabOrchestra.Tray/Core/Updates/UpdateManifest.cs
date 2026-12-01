using System.Buffers;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace LabOrchestra.Tray.Core.Updates;

public sealed class UpdateException(string message) : Exception(message);

/// <summary>The download for one platform.</summary>
public sealed record UpdatePackage(string Url, long Size, string Sha256);

/// <summary>What the version file of a channel says: the newest version, and for each platform where to get it and what it must contain.</summary>
public sealed record UpdateManifest(
	string Channel, string Version, string Released, int Protocol, int Layout, string Commit, string Notes,
	IReadOnlyDictionary<string, UpdatePackage> Packages);

/// <summary>A public key whose signature the app believes.</summary>
public sealed record UpdateKey(string Name, byte[] PublicKey)
{
	public string Id => SignedManifest.KeyId(PublicKey);
}

/// <summary>The version file as it is published: <c>{"format": 1, "payload": base64, "signatures": [{"key": id, "signature": base64}]}</c>.
/// The signature (ECDSA P-256, SHA-256) is over the exact bytes of the payload, so nothing has to be brought into a canonical form, and the
/// payload is only read after a signature has been found to be good. Shared with the signing tool (packaging/sign): one implementation.
/// <b>Installed apps read this format: only add to it; anything else needs a new format number and a new address.</b></summary>
public static class SignedManifest
{
	public const int Format = 1;

	/// <summary>Signed together with the payload, so that a signature made with one of these keys for anything else is not one of a version file.</summary>
	private static readonly byte[] Context = "LabOrchestra update manifest 1\n"u8.ToArray();

	public static string KeyId(byte[] publicKey) => Convert.ToHexStringLower(SHA256.HashData(publicKey))[..16];

	/// <summary>The public keys of an update-keys.json: <c>{"keys": [{"name": …, "public_key": base64}]}</c>.</summary>
	public static IReadOnlyList<UpdateKey> ReadKeys(string json) => Reading("The list of update keys", () =>
	{
		using var document = JsonDocument.Parse(json);
		return document.RootElement.GetProperty("keys").EnumerateArray()
			.Select(k => new UpdateKey(Text(k, "name"), Convert.FromBase64String(Text(k, "public_key")))).ToArray();
	});

	/// <summary>The bytes that get signed.</summary>
	public static byte[] Payload(UpdateManifest manifest) => Write(w =>
	{
		w.WriteString("channel", manifest.Channel);
		w.WriteString("version", manifest.Version);
		w.WriteString("released", manifest.Released);
		w.WriteNumber("protocol", manifest.Protocol);
		w.WriteNumber("layout", manifest.Layout);
		w.WriteString("commit", manifest.Commit);
		w.WriteString("notes", manifest.Notes);
		w.WriteStartObject("packages");
		foreach (var (platform, package) in manifest.Packages.OrderBy(p => p.Key, StringComparer.Ordinal))
		{
			w.WriteStartObject(platform);
			w.WriteString("url", package.Url);
			w.WriteNumber("size", package.Size);
			w.WriteString("sha256", package.Sha256);
			w.WriteEndObject();
		}
		w.WriteEndObject();
	});

	public static string Sign(UpdateManifest manifest, ECDsa key)
	{
		var payload = Payload(manifest);
		var signature = key.SignData([.. Context, .. payload], HashAlgorithmName.SHA256);
		return Encoding.UTF8.GetString(Write(w =>
		{
			w.WriteNumber("format", Format);
			w.WriteString("payload", Convert.ToBase64String(payload));
			w.WriteStartArray("signatures");
			w.WriteStartObject();
			w.WriteString("key", KeyId(key.ExportSubjectPublicKeyInfo()));
			w.WriteString("signature", Convert.ToBase64String(signature));
			w.WriteEndObject();
			w.WriteEndArray();
		})) + "\n";
	}

	/// <summary>The content of a version file that one of the trusted keys has signed, for the channel that was asked for.
	/// Throws <see cref="UpdateException"/> with a message for the user otherwise.</summary>
	public static UpdateManifest Verify(string file, IReadOnlyList<UpdateKey> trusted, string channel)
	{
		if (trusted.Count == 0) throw new UpdateException("This build of LabOrchestra has no update keys, so it cannot check updates.");
		var payload = Reading("The version file", () =>
		{
			using var document = JsonDocument.Parse(file);
			var root = document.RootElement;
			if (root.GetProperty("format").GetInt32() != Format) throw new UpdateException("The version file has a newer format than this LabOrchestra reads. Install the new version by hand.");
			var bytes = Convert.FromBase64String(Text(root, "payload"));
			byte[] signed = [.. Context, .. bytes];
			foreach (var entry in root.GetProperty("signatures").EnumerateArray())
				foreach (var key in trusted.Where(k => k.Id == Text(entry, "key")))
				{
					using var ecdsa = ECDsa.Create();
					ecdsa.ImportSubjectPublicKeyInfo(key.PublicKey, out _);
					if (ecdsa.VerifyData(signed, Convert.FromBase64String(Text(entry, "signature")), HashAlgorithmName.SHA256)) return bytes;
				}
			throw new UpdateException("The version file is not signed with a key that this LabOrchestra trusts.");
		});
		var manifest = Reading("The version file", () => Parse(payload));
		// signed, but is it what was asked for? (a test release must not be passed off as a stable one)
		if (manifest.Channel != channel) throw new UpdateException($"The version file is for the channel '{manifest.Channel}', not '{channel}'.");
		return manifest;
	}

	private static UpdateManifest Parse(byte[] payload)
	{
		using var document = JsonDocument.Parse(payload);
		var root = document.RootElement;
		var version = Text(root, "version");
		if (!InstallLayout.IsVersion(version)) throw new UpdateException($"The version file names '{version}', which is not a version.");
		var packages = new Dictionary<string, UpdatePackage>();
		foreach (var item in root.GetProperty("packages").EnumerateObject())
		{
			var package = new UpdatePackage(Text(item.Value, "url"), item.Value.GetProperty("size").GetInt64(), Text(item.Value, "sha256"));
			Check(package);
			packages.Add(item.Name, package);
		}
		return new(Text(root, "channel"), version, Text(root, "released"), root.GetProperty("protocol").GetInt32(), root.GetProperty("layout").GetInt32(),
			Text(root, "commit"), Text(root, "notes"), packages);
	}

	/// <summary>https, except from this computer (tests).</summary>
	public static void Check(UpdatePackage package)
	{
		if (!Uri.TryCreate(package.Url, UriKind.Absolute, out var url) || !(url.Scheme == Uri.UriSchemeHttps || (url.Scheme == Uri.UriSchemeHttp && url.IsLoopback)))
			throw new UpdateException($"'{package.Url}' is not an https address.");
		if (package.Size <= 0 || package.Sha256.Length != 64 || !package.Sha256.All(char.IsAsciiHexDigitLower))
			throw new UpdateException($"The size or checksum of {package.Url} is not usable.");
	}

	private static string Text(JsonElement parent, string name) => parent.GetProperty(name).GetString() ?? throw new FormatException($"'{name}' is empty");

	private static T Reading<T>(string what, Func<T> read)
	{
		try { return read(); }
		catch (Exception e) when (e is JsonException or FormatException or KeyNotFoundException or InvalidOperationException or CryptographicException or ArgumentException)
		{
			throw new UpdateException($"{what} cannot be read: {e.Message}");
		}
	}

	// written by hand: the tray app is trimmed and cannot serialize types by reflection
	private static byte[] Write(Action<Utf8JsonWriter> content)
	{
		var buffer = new ArrayBufferWriter<byte>();
		using (var writer = new Utf8JsonWriter(buffer))
		{
			writer.WriteStartObject();
			content(writer);
			writer.WriteEndObject();
		}
		return buffer.WrittenSpan.ToArray();
	}
}
