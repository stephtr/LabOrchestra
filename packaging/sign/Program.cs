using System.Diagnostics;
using System.Formats.Tar;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using LabOrchestra.Tray.Core;
using LabOrchestra.Tray.Core.Updates;

const string Help = """
	laborchestra-sign keys   [--folder <for the private keys>] [--replace]
	    Makes the two update keys (everyday and spare). The private keys are saved encrypted, outside the repository; the public ones go into
	    the tray app (desktop/LabOrchestra.Tray/update-keys.json), which is to be committed.

	laborchestra-sign sign   --packages <folder> --base-url <where the packages will be> --notes <file> [--out stable.json] [--key <private key>]
	    Writes the signed version file for the three packages in the folder: stable.json for a version without a suffix (and preview.json with the
	    same version, for those who follow the test versions), preview.json for a version with a suffix (0.2.0-rc.1).

	laborchestra-sign verify <version file> [--packages <folder>] [--channel stable]
	    Checks a version file as the tray app would, and the packages against it.

	All take --keys-file <update-keys.json> (default: the one in this repository).
	""";
const string PassphraseVariable = "LABORCHESTRA_SIGNING_PASSPHRASE"; // for tests; a terminal asks
string[] platforms = ["linux-x64", "osx-arm64", "win-x64"];

try
{
	switch (args.FirstOrDefault())
	{
		case "keys": MakeKeys(); return 0;
		case "sign": Sign(); return 0;
		case "verify": Verify(); return 0;
		default:
			Console.WriteLine(Help);
			return args.Length == 0 || args[0] is "help" or "--help" or "-h" ? 0 : 2;
	}
}
catch (Exception e) when (e is UpdateException or InvalidOperationException or IOException or UnauthorizedAccessException or CryptographicException or JsonException)
{
	Console.Error.WriteLine("Error: " + e.Message);
	return 1;
}

string? Option(string name)
{
	var at = Array.IndexOf(args, name);
	if (at < 0) return null;
	return at + 1 < args.Length ? args[at + 1] : throw new InvalidOperationException($"{name} needs a value");
}

string Required(string name) => Option(name) ?? throw new InvalidOperationException($"{name} is missing (see --help)");

static string? RepositoryOf(string folder)
{
	for (var dir = new DirectoryInfo(Path.GetFullPath(folder)); dir is not null; dir = dir.Parent)
		if (Directory.Exists(Path.Combine(dir.FullName, ".git")) || File.Exists(Path.Combine(dir.FullName, ".git"))) return dir.FullName;
	return null;
}

string KeysFile()
{
	if (Option("--keys-file") is { } named) return Path.GetFullPath(named);
	foreach (var start in new[] { Directory.GetCurrentDirectory(), AppContext.BaseDirectory })
		for (var dir = new DirectoryInfo(start); dir is not null; dir = dir.Parent)
		{
			var file = Path.Combine(dir.FullName, "desktop", "LabOrchestra.Tray", "update-keys.json");
			if (File.Exists(file)) return file;
		}
	throw new InvalidOperationException("update-keys.json was not found: run this in the repository, or name it with --keys-file");
}

static string DefaultKeyFolder() => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".laborchestra-signing");

static string AskPassphrase(string question)
{
	if (Environment.GetEnvironmentVariable(PassphraseVariable) is { Length: > 0 } set) return set;
	if (Console.IsInputRedirected) throw new InvalidOperationException("The passphrase is asked for in a terminal: run this in one yourself");
	Console.Write(question + " ");
	var typed = new StringBuilder();
	while (true)
	{
		var key = Console.ReadKey(intercept: true);
		if (key.Key == ConsoleKey.Enter) break;
		if (key.Key == ConsoleKey.Backspace) { if (typed.Length > 0) typed.Length--; }
		else if (!char.IsControl(key.KeyChar)) typed.Append(key.KeyChar);
	}
	Console.WriteLine();
	return typed.ToString();
}

void MakeKeys()
{
	var folder = Path.GetFullPath(Option("--folder") ?? DefaultKeyFolder());
	if (RepositoryOf(folder) is { } repository) throw new InvalidOperationException($"{folder} lies in the git repository {repository}: private keys must not be in one");
	var keysFile = KeysFile();
	if (File.Exists(keysFile) && SignedManifest.ReadKeys(File.ReadAllText(keysFile)).Count > 0 && !args.Contains("--replace"))
		throw new InvalidOperationException($"{keysFile} has keys already. Released copies only believe those: with new keys they could not be updated. (--replace if nothing was released with them.)");
	string[] names = ["release", "spare"];
	foreach (var name in names)
		if (File.Exists(Path.Combine(folder, name + ".key.pem"))) throw new InvalidOperationException($"{Path.Combine(folder, name + ".key.pem")} exists: it is not overwritten");

	// all questions first, so that nothing is left half done
	var passphrases = names.Select(name =>
	{
		var first = AskPassphrase($"Passphrase for the {name} key (12 characters or more):");
		if (first.Length < 12) throw new InvalidOperationException("The passphrase needs at least 12 characters");
		if (AskPassphrase("The same again:") != first) throw new InvalidOperationException("The two differ");
		return first;
	}).ToArray();

	if (OperatingSystem.IsWindows()) Directory.CreateDirectory(folder);
	else Directory.CreateDirectory(folder, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
	var entries = new List<(string Name, string PublicKey, string Id)>();
	foreach (var (name, passphrase) in names.Zip(passphrases))
	{
		using var key = ECDsa.Create(ECCurve.NamedCurves.nistP256);
		var pem = key.ExportEncryptedPkcs8PrivateKeyPem(passphrase, new PbeParameters(PbeEncryptionAlgorithm.Aes256Cbc, HashAlgorithmName.SHA256, 600_000));
		var options = new FileStreamOptions { Mode = FileMode.CreateNew, Access = FileAccess.Write };
		if (!OperatingSystem.IsWindows()) options.UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite;
		using (var writer = new StreamWriter(new FileStream(Path.Combine(folder, name + ".key.pem"), options))) writer.Write(pem + "\n");
		var publicKey = key.ExportSubjectPublicKeyInfo();
		entries.Add((name, Convert.ToBase64String(publicKey), SignedManifest.KeyId(publicKey)));
	}
	var json = "{\n\t\"keys\": [\n" + string.Join(",\n", entries.Select(e => $"\t\t{{\"name\": \"{e.Name}\", \"public_key\": \"{e.PublicKey}\"}}")) + "\n\t]\n}\n";
	File.WriteAllText(keysFile, json);
	foreach (var e in entries) Console.WriteLine($"{e.Name,-8} key {e.Id}");
	Console.WriteLine($"""

		Private keys (encrypted): {folder}
		Public keys:              {keysFile}

		Now:
		 1. Back up release.key.pem and its passphrase (e.g. in your password manager).
		 2. Move spare.key.pem somewhere offline, with its passphrase, and delete it here. It is only for when the release key is lost or stolen.
		 3. Commit {Path.GetFileName(keysFile)}. Releases built without these keys cannot be updated.
		""");
}

/// <summary>The release.json inside a package: what the package says it is.</summary>
static JsonElement ReleaseInfo(string archive)
{
	var found = new List<JsonElement>();
	void Look(string name, Func<Stream> open)
	{
		if (!name.EndsWith("/release.json", StringComparison.Ordinal)) return;
		using var stream = open();
		using var document = JsonDocument.Parse(stream);
		if (document.RootElement.TryGetProperty("name", out var n) && n.ValueEquals("LabOrchestra")) found.Add(document.RootElement.Clone());
	}
	if (archive.EndsWith(".zip", StringComparison.OrdinalIgnoreCase))
	{
		using var zip = ZipFile.OpenRead(archive);
		foreach (var entry in zip.Entries) Look(entry.FullName.Replace('\\', '/'), entry.Open);
	}
	else if (archive.EndsWith(".dmg", StringComparison.OrdinalIgnoreCase))
	{
		// a disk image (macOS): mount it read-only and out of sight, read the file, detach
		var mount = Path.Combine(Path.GetTempPath(), "lo-sign-" + Guid.NewGuid().ToString("N"));
		Directory.CreateDirectory(mount);
		Shell("hdiutil", "attach", archive, "-nobrowse", "-readonly", "-noverify", "-noautoopen", "-mountpoint", mount);
		try
		{
			var file = Path.Combine(mount, "LabOrchestra.app", "Contents", "Resources", "server", "release.json");
			if (File.Exists(file)) Look("LabOrchestra.app/Contents/Resources/server/release.json", () => File.OpenRead(file));
		}
		finally { Shell("hdiutil", "detach", mount, "-force"); Directory.Delete(mount); }
	}
	else
	{
		using var file = File.OpenRead(archive);
		using var unzipped = new GZipStream(file, CompressionMode.Decompress);
		using var tar = new TarReader(unzipped);
		while (tar.GetNextEntry() is { } entry)
			if (entry.DataStream is { } data) Look(entry.Name, () => data);
	}
	return found.Count == 1 ? found[0] : throw new InvalidOperationException($"{Path.GetFileName(archive)} is not a LabOrchestra package (it has {found.Count} release.json files)");
}

static void Shell(string program, params string[] arguments)
{
	var start = new ProcessStartInfo(program) { RedirectStandardOutput = true, RedirectStandardError = true };
	foreach (var a in arguments) start.ArgumentList.Add(a);
	using var process = Process.Start(start)!;
	var error = process.StandardError.ReadToEndAsync();
	process.StandardOutput.ReadToEnd();
	process.WaitForExit();
	if (process.ExitCode != 0) throw new InvalidOperationException($"{program} failed: {error.Result.Trim()}");
}

static string Hash(string file)
{
	using var stream = File.OpenRead(file);
	return Convert.ToHexStringLower(SHA256.HashData(stream));
}

static IEnumerable<string> Packages(string folder) =>
	Directory.GetFiles(folder, "LabOrchestra-*").Where(f => f.EndsWith(".zip", StringComparison.Ordinal) || f.EndsWith(".tar.gz", StringComparison.Ordinal) || f.EndsWith(".dmg", StringComparison.Ordinal)).Order(StringComparer.Ordinal);

static string? TaggedCommit(string tag)
{
	try
	{
		var start = new ProcessStartInfo("git") { RedirectStandardOutput = true, RedirectStandardError = true };
		foreach (var a in new[] { "rev-parse", "--verify", "--quiet", $"refs/tags/{tag}^{{commit}}" }) start.ArgumentList.Add(a);
		using var git = Process.Start(start)!;
		var output = git.StandardOutput.ReadToEnd().Trim();
		git.WaitForExit();
		return git.ExitCode == 0 ? output : null;
	}
	catch (System.ComponentModel.Win32Exception) { return null; }
}

void Sign()
{
	var folder = Path.GetFullPath(Required("--packages"));
	var baseUrl = Required("--base-url").TrimEnd('/');
	var notes = File.ReadAllText(Required("--notes")).Trim();
	var trusted = SignedManifest.ReadKeys(File.ReadAllText(KeysFile()));

	var packages = new Dictionary<string, UpdatePackage>();
	var infos = new List<(string File, JsonElement Info)>();
	foreach (var archive in Packages(folder))
	{
		var info = ReleaseInfo(archive);
		foreach (var needed in new[] { "version", "platform", "protocol", "layout", "commit" })
			if (!info.TryGetProperty(needed, out _)) throw new InvalidOperationException($"{Path.GetFileName(archive)}: its release.json does not say its '{needed}'");
		var platform = info.GetProperty("platform").GetString()!;
		var package = new UpdatePackage($"{baseUrl}/{Path.GetFileName(archive)}", new FileInfo(archive).Length, Hash(archive));
		SignedManifest.Check(package);
		if (!packages.TryAdd(platform, package)) throw new InvalidOperationException($"There are two packages for {platform} in {folder}");
		infos.Add((Path.GetFileName(archive), info));
	}
	if (!packages.Keys.Order(StringComparer.Ordinal).SequenceEqual(platforms))
		throw new InvalidOperationException($"A release has a package each for {string.Join(", ", platforms)}; {folder} has: {(packages.Count == 0 ? "none" : string.Join(", ", packages.Keys.Order()))}");
	string Same(string name)
	{
		var values = infos.Select(i => i.Info.GetProperty(name).ToString()).Distinct().ToArray();
		return values.Length == 1 ? values[0] : throw new InvalidOperationException($"The packages differ in '{name}': {string.Join(", ", infos.Select(i => $"{i.File}: {i.Info.GetProperty(name)}"))}");
	}
	var version = Same("version");
	var commit = Same("commit");
	var channel = version.Contains('-') ? "preview" : "stable";
	var manifest = new UpdateManifest(channel, version, DateTime.UtcNow.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'"),
		int.Parse(Same("protocol")), int.Parse(Same("layout")), commit, notes, packages);

	Console.WriteLine($"LabOrchestra {version}, channel {channel}, commit {commit}");
	foreach (var (platform, package) in packages.OrderBy(p => p.Key)) Console.WriteLine($"  {platform,-10} {package.Size / 1e6,6:0.0} MB  {package.Sha256}");
	var tagged = TaggedCommit("v" + version);
	if (tagged == commit) Console.WriteLine($"The commit is the one tagged v{version} here.");
	else Console.WriteLine(tagged is null ? $"WARNING: there is no tag v{version} here to compare the commit with." : $"WARNING: v{version} here is commit {tagged}, not the one the packages name.");
	Console.WriteLine("Your signature tells every installed LabOrchestra to trust these files. Sign only what you have checked.");

	var keyFile = Path.GetFullPath(Option("--key") ?? Path.Combine(DefaultKeyFolder(), "release.key.pem"));
	if (!File.Exists(keyFile)) throw new InvalidOperationException($"There is no private key at {keyFile} (--key)");
	using var key = ECDsa.Create();
	try { key.ImportFromEncryptedPem(File.ReadAllText(keyFile), AskPassphrase($"Passphrase of {Path.GetFileName(keyFile)} (Ctrl+C: do not sign):")); }
	catch (CryptographicException) { throw new InvalidOperationException("Wrong passphrase, or not a private key of this tool"); }

	var signed = SignedManifest.Sign(manifest, key);
	SignedManifest.Verify(signed, trusted, channel); // the app must believe it: fails for a key that is not built into it
	var output = Path.GetFullPath(Option("--out") ?? Path.Combine(folder, channel + ".json"));
	File.WriteAllText(output, signed);
	Console.WriteLine($"Signed version file: {output}");
	if (channel == "stable")
	{
		// a stable version is also the newest one for those who follow the test versions: otherwise they would stay behind it
		var preview = manifest with { Channel = "preview" };
		var previewSigned = SignedManifest.Sign(preview, key);
		SignedManifest.Verify(previewSigned, trusted, "preview");
		var previewOutput = Path.Combine(Path.GetDirectoryName(output)!, "preview.json");
		File.WriteAllText(previewOutput, previewSigned);
		Console.WriteLine($"Signed version file for the test versions' channel: {previewOutput}");
	}
}

void Verify()
{
	if (args.Length < 2 || args[1].StartsWith("--", StringComparison.Ordinal)) throw new InvalidOperationException("verify needs the version file");
	var manifest = SignedManifest.Verify(File.ReadAllText(args[1]), SignedManifest.ReadKeys(File.ReadAllText(KeysFile())), Option("--channel") ?? "stable");
	Console.WriteLine($"Good signature: LabOrchestra {manifest.Version}, channel {manifest.Channel}, commit {manifest.Commit}");
	if (Option("--packages") is not { } folder) return;
	foreach (var (platform, package) in manifest.Packages.OrderBy(p => p.Key))
	{
		var file = Path.Combine(folder, Path.GetFileName(new Uri(package.Url).LocalPath));
		if (!File.Exists(file)) throw new InvalidOperationException($"{Path.GetFileName(file)} is not in {folder}");
		if (new FileInfo(file).Length != package.Size || Hash(file) != package.Sha256) throw new InvalidOperationException($"{Path.GetFileName(file)} is not the file that was signed");
		Console.WriteLine($"  {platform}: {Path.GetFileName(file)} is the signed file");
	}
}
