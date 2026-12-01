using System.Net;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;

namespace LabOrchestra.Server.Network;

/// <summary>
/// The one certificate of this server for the lab network: self-signed and <b>not</b> a certificate authority, so that a computer that trusts it
/// trusts this server under its names and nothing else. It is kept in the data folder (the key never leaves it) and made again only when a name is
/// added, when it has run out, or on request: every new one has to be trusted again on every other computer.
/// </summary>
public static class ServerCertificate
{
	/// <summary>Apple refuses server certificates that are valid for more than 825 days.</summary>
	public const int ValidDays = 820;
	/// <summary>From this many days before the end, the tray app and the dashboard warn.</summary>
	public const int WarnDays = 60;

	public static string PrivateFile(string dataDir) => Path.Combine(dataDir, "network", "certificate.pfx");
	public static string PublicFile(string dataDir) => Path.Combine(dataDir, "network", "certificate.pem");

	/// <summary>The kept certificate if it serves these names today, else a new one. <paramref name="why"/> says why it is new (null: it is not).</summary>
	public static X509Certificate2 LoadOrCreate(string dataDir, string[] names, out string? why)
	{
		why = null;
		var file = PrivateFile(dataDir);
		if (File.Exists(file))
		{
			try
			{
				var kept = X509CertificateLoader.LoadPkcs12FromFile(file, null);
				var missing = names.Except(Names(kept)).ToArray();
				if (missing.Length > 0) why = $"the old one is not valid for {string.Join(", ", missing)}";
				else if (kept.NotAfter.ToUniversalTime() <= DateTime.UtcNow) why = "the old one has run out";
				else return kept;
				kept.Dispose();
			}
			catch (CryptographicException e) { why = $"the old one cannot be read ({e.Message})"; }
		}
		else why = "there was none";
		return Create(dataDir, names);
	}

	public static X509Certificate2 Create(string dataDir, string[] names)
	{
		using var key = ECDsa.Create(ECCurve.NamedCurves.nistP256);
		// the name shown in certificate lists; what counts for the connection are the alternative names below
		var subject = new X500DistinguishedNameBuilder();
		subject.AddCommonName(names[0].Length <= 64 ? names[0] : names[0][..64]);
		subject.AddOrganizationName("LabOrchestra");
		var request = new CertificateRequest(subject.Build(), key, HashAlgorithmName.SHA256);
		request.CertificateExtensions.Add(new X509BasicConstraintsExtension(false, false, 0, true)); // not a certificate authority
		request.CertificateExtensions.Add(new X509KeyUsageExtension(X509KeyUsageFlags.DigitalSignature, true));
		request.CertificateExtensions.Add(new X509EnhancedKeyUsageExtension([new Oid("1.3.6.1.5.5.7.3.1")], false)); // for a server only
		var alternative = new SubjectAlternativeNameBuilder();
		foreach (var name in names)
			if (IPAddress.TryParse(name, out var address)) alternative.AddIpAddress(address);
			else alternative.AddDnsName(name);
		request.CertificateExtensions.Add(alternative.Build());
		var identifier = new X509SubjectKeyIdentifierExtension(request.PublicKey, false);
		request.CertificateExtensions.Add(identifier);
		request.CertificateExtensions.Add(X509AuthorityKeyIdentifierExtension.CreateFromSubjectKeyIdentifier(identifier));
		var from = DateTimeOffset.UtcNow.AddDays(-1); // another computer's clock may be a little behind
		using var made = request.CreateSelfSigned(from, from.AddDays(ValidDays));

		Write(PrivateFile(dataDir), made.Export(X509ContentType.Pkcs12), secret: true);
		Write(PublicFile(dataDir), System.Text.Encoding.ASCII.GetBytes(made.ExportCertificatePem() + "\n"), secret: false);
		// loaded again from the file: Windows cannot serve TLS with a key that only lives in memory
		return X509CertificateLoader.LoadPkcs12FromFile(PrivateFile(dataDir), null);
	}

	private static void Write(string file, byte[] content, bool secret)
	{
		Directory.CreateDirectory(Path.GetDirectoryName(file)!);
		var temporary = file + ".tmp";
		File.Delete(temporary);
		var options = new FileStreamOptions { Mode = FileMode.CreateNew, Access = FileAccess.Write };
		if (!OperatingSystem.IsWindows()) options.UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite | (secret ? 0 : UnixFileMode.GroupRead | UnixFileMode.OtherRead); // from the start, never readable by others
		using (var stream = new FileStream(temporary, options)) stream.Write(content);
		File.Move(temporary, file, overwrite: true);
	}

	public static string[] Names(X509Certificate2 certificate)
	{
		var names = new List<string>();
		foreach (var extension in certificate.Extensions.OfType<X509SubjectAlternativeNameExtension>())
		{
			names.AddRange(extension.EnumerateDnsNames().Select(n => n.ToLowerInvariant()));
			names.AddRange(extension.EnumerateIPAddresses().Select(a => a.ToString()));
		}
		return [.. names];
	}

	/// <summary>SHA-256 of the certificate, as people compare it: AB:CD:…</summary>
	public static string Fingerprint(X509Certificate2 certificate) => string.Join(':', SHA256.HashData(certificate.RawData).Select(b => b.ToString("X2")));
}
