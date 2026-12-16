using System.Net;
using System.Text;

namespace LabOrchestra.Server.Network.Dhcp;

public enum DhcpType : byte { Discover = 1, Offer = 2, Request = 3, Decline = 4, Ack = 5, Nak = 6, Release = 7, Inform = 8 }

/// <summary>A DHCP message (RFC 2131, options RFC 2132): only what a server for a few instruments needs. Reading refuses anything that is no
/// client request; <see cref="Reply"/> builds the answer to one.</summary>
public sealed class DhcpMessage
{
	public byte Op, HType, HLen, Hops;
	public uint Xid;
	public ushort Secs, Flags;
	public IPAddress CiAddr = IPAddress.Any, YiAddr = IPAddress.Any, SiAddr = IPAddress.Any, GiAddr = IPAddress.Any;
	public byte[] ClientHardware = new byte[16];
	public Dictionary<byte, byte[]> Options = new();

	private static readonly byte[] Cookie = [99, 130, 83, 99];
	public const int MinimumLength = 240;

	public DhcpType? Type => Options.TryGetValue(53, out var v) && v.Length == 1 ? (DhcpType)v[0] : null;
	public bool Broadcast => (Flags & 0x8000) != 0;
	/// <summary>The client's hardware address as <c>aa:bb:cc:dd:ee:ff</c>.</summary>
	public string Mac => string.Join(':', ClientHardware.Take(Math.Min((int)HLen, 16)).Select(b => b.ToString("x2")));
	public string? Text(byte option) => Options.TryGetValue(option, out var v) && v.Length > 0 ? Encoding.ASCII.GetString(v).TrimEnd('\0') : null;
	public IPAddress? Address(byte option) => Options.TryGetValue(option, out var v) && v.Length == 4 ? new IPAddress(v) : null;

	public static DhcpMessage? Parse(ReadOnlySpan<byte> data)
	{
		if (data.Length < MinimumLength || !data.Slice(236, 4).SequenceEqual(Cookie)) return null;
		var m = new DhcpMessage
		{
			Op = data[0], HType = data[1], HLen = data[2], Hops = data[3],
			Xid = (uint)(data[4] << 24 | data[5] << 16 | data[6] << 8 | data[7]),
			Secs = (ushort)(data[8] << 8 | data[9]), Flags = (ushort)(data[10] << 8 | data[11]),
			CiAddr = new IPAddress(data.Slice(12, 4)), YiAddr = new IPAddress(data.Slice(16, 4)),
			SiAddr = new IPAddress(data.Slice(20, 4)), GiAddr = new IPAddress(data.Slice(24, 4)),
			ClientHardware = data.Slice(28, 16).ToArray(),
		};
		if (m.Op != 1 || m.HLen is 0 or > 16) return null; // a request from a client
		for (var i = 240; i < data.Length;)
		{
			var code = data[i++];
			if (code == 0) continue; // padding
			if (code == 255) break;
			if (i >= data.Length) return null;
			var length = data[i++];
			if (i + length > data.Length) return null;
			m.Options[code] = data.Slice(i, length).ToArray();
			i += length;
		}
		return m.Type is null ? null : m;
	}

	/// <summary>The answer to this request: same transaction and hardware address, the given type, address and options.</summary>
	public byte[] Reply(DhcpType type, IPAddress yiaddr, IPAddress server, IEnumerable<(byte Code, byte[] Value)> options)
	{
		var buffer = new byte[576];
		buffer[0] = 2; buffer[1] = HType; buffer[2] = HLen;
		buffer[4] = (byte)(Xid >> 24); buffer[5] = (byte)(Xid >> 16); buffer[6] = (byte)(Xid >> 8); buffer[7] = (byte)Xid;
		buffer[10] = (byte)(Flags >> 8); buffer[11] = (byte)Flags;
		yiaddr.GetAddressBytes().CopyTo(buffer, 16);
		server.GetAddressBytes().CopyTo(buffer, 20);
		GiAddr.GetAddressBytes().CopyTo(buffer, 24);
		ClientHardware.CopyTo(buffer, 28);
		Cookie.CopyTo(buffer, 236);
		var at = 240;
		void Put(byte code, byte[] value) { buffer[at++] = code; buffer[at++] = (byte)value.Length; value.CopyTo(buffer, at); at += value.Length; }
		Put(53, [(byte)type]);
		Put(54, server.GetAddressBytes());
		foreach (var (code, value) in options) Put(code, value);
		buffer[at++] = 255;
		return buffer.AsSpan(0, Math.Max(at, 300)).ToArray();
	}

	public static byte[] Number(uint value) => [(byte)(value >> 24), (byte)(value >> 16), (byte)(value >> 8), (byte)value];
}
