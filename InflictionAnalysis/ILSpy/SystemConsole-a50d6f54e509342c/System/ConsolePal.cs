using System.IO;
using System.Runtime.InteropServices;
using System.Text;

namespace System;

internal static class ConsolePal
{
	[Flags]
	internal enum ControlKeyState
	{
		RightAltPressed = 1,
		LeftAltPressed = 2,
		RightCtrlPressed = 4,
		LeftCtrlPressed = 8,
		ShiftPressed = 0x10,
		NumLockOn = 0x20,
		ScrollLockOn = 0x40,
		CapsLockOn = 0x80,
		EnhancedKey = 0x100
	}

	private sealed class WindowsConsoleStream : ConsoleStream
	{
		private readonly bool _isPipe;

		private nint _handle;

		private readonly bool _useFileAPIs;

		internal WindowsConsoleStream(nint handle, FileAccess access, bool useFileAPIs)
			: base(access)
		{
			_handle = handle;
			_isPipe = Interop.Kernel32.GetFileType(handle) == 3;
			_useFileAPIs = useFileAPIs;
		}

		protected override void Dispose(bool disposing)
		{
			_handle = IntPtr.Zero;
			base.Dispose(disposing);
		}

		public override int Read(Span<byte> buffer)
		{
			int num = ReadFileNative(_handle, buffer, _isPipe, out var bytesRead, _useFileAPIs);
			if (num != 0)
			{
				throw Win32Marshal.GetExceptionForWin32Error(num);
			}
			return bytesRead;
		}

		public override void Write(ReadOnlySpan<byte> buffer)
		{
			int num = WriteFileNative(_handle, buffer, _useFileAPIs);
			if (num != 0)
			{
				throw Win32Marshal.GetExceptionForWin32Error(num);
			}
		}

		public override void Flush()
		{
			if (_handle == IntPtr.Zero)
			{
				throw Error.GetFileNotOpen();
			}
			base.Flush();
		}

		private unsafe static int ReadFileNative(nint hFile, Span<byte> buffer, bool isPipe, out int bytesRead, bool useFileAPIs)
		{
			if (buffer.IsEmpty)
			{
				bytesRead = 0;
				return 0;
			}
			bool flag;
			fixed (byte* ptr = buffer)
			{
				if (useFileAPIs)
				{
					flag = Interop.Kernel32.ReadFile(hFile, ptr, buffer.Length, out bytesRead, IntPtr.Zero) != 0;
				}
				else
				{
					flag = Interop.Kernel32.ReadConsole(hFile, ptr, buffer.Length / 2, out var lpNumberOfCharsRead, IntPtr.Zero);
					bytesRead = lpNumberOfCharsRead * 2;
				}
			}
			if (flag)
			{
				return 0;
			}
			int lastPInvokeError = Marshal.GetLastPInvokeError();
			if (lastPInvokeError == 232 || lastPInvokeError == 109)
			{
				return 0;
			}
			return lastPInvokeError;
		}

		internal unsafe static int WriteFileNative(nint hFile, ReadOnlySpan<byte> bytes, bool useFileAPIs)
		{
			if (bytes.IsEmpty)
			{
				return 0;
			}
			bool flag;
			fixed (byte* ptr = bytes)
			{
				flag = ((!useFileAPIs) ? Interop.Kernel32.WriteConsole(hFile, ptr, bytes.Length / 2, out var _, IntPtr.Zero) : (Interop.Kernel32.WriteFile(hFile, ptr, bytes.Length, out var _, IntPtr.Zero) != 0));
			}
			if (flag)
			{
				return 0;
			}
			int lastPInvokeError = Marshal.GetLastPInvokeError();
			if (lastPInvokeError == 232 || lastPInvokeError == 109 || lastPInvokeError == 233)
			{
				return 0;
			}
			return lastPInvokeError;
		}
	}

	private static readonly object s_readKeySyncObject = new object();

	private static Interop.INPUT_RECORD _cachedInputRecord;

	private static volatile bool _haveReadDefaultColors;

	private static volatile byte _defaultColors;

	private static nint InvalidHandleValue => new IntPtr(-1);

	private static nint InputHandle => Interop.Kernel32.GetStdHandle(-10);

	private static nint OutputHandle => Interop.Kernel32.GetStdHandle(-11);

	private static nint ErrorHandle => Interop.Kernel32.GetStdHandle(-12);

	public static Encoding InputEncoding => EncodingHelper.GetSupportedConsoleEncoding((int)Interop.Kernel32.GetConsoleCP());

	public static Encoding OutputEncoding => EncodingHelper.GetSupportedConsoleEncoding((int)Interop.Kernel32.GetConsoleOutputCP());

	public static bool NumberLock
	{
		get
		{
			try
			{
				return (Interop.User32.GetKeyState(144) & 1) == 1;
			}
			catch (Exception)
			{
				throw new PlatformNotSupportedException();
			}
		}
	}

	public static bool CapsLock
	{
		get
		{
			try
			{
				return (Interop.User32.GetKeyState(20) & 1) == 1;
			}
			catch (Exception)
			{
				throw new PlatformNotSupportedException();
			}
		}
	}

	public static bool KeyAvailable
	{
		get
		{
			if (_cachedInputRecord.EventType == 1)
			{
				return true;
			}
			while (true)
			{
				if (!Interop.Kernel32.PeekConsoleInput(InputHandle, out var buffer, 1, out var numEventsRead))
				{
					int lastPInvokeError = Marshal.GetLastPInvokeError();
					if (lastPInvokeError == 6)
					{
						throw new InvalidOperationException(SR.InvalidOperation_ConsoleKeyAvailableOnFile);
					}
					throw Win32Marshal.GetExceptionForWin32Error(lastPInvokeError, "stdin");
				}
				if (numEventsRead == 0)
				{
					return false;
				}
				if (IsReadKeyEvent(ref buffer))
				{
					break;
				}
				if (!Interop.Kernel32.ReadConsoleInput(InputHandle, out var _, 1, out var _))
				{
					throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
				}
			}
			return true;
		}
	}

	public static bool TreatControlCAsInput
	{
		get
		{
			nint inputHandle = InputHandle;
			if (inputHandle == InvalidHandleValue)
			{
				throw new IOException(SR.IO_NoConsole);
			}
			if (!Interop.Kernel32.GetConsoleMode(inputHandle, out var mode))
			{
				throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
			}
			return (mode & 1) == 0;
		}
		set
		{
			nint inputHandle = InputHandle;
			if (inputHandle == InvalidHandleValue)
			{
				throw new IOException(SR.IO_NoConsole);
			}
			if (!Interop.Kernel32.GetConsoleMode(inputHandle, out var mode))
			{
				throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
			}
			mode = ((!value) ? (mode | 1) : (mode & -2));
			if (!Interop.Kernel32.SetConsoleMode(inputHandle, mode))
			{
				throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
			}
		}
	}

	public static ConsoleColor BackgroundColor
	{
		get
		{
			Interop.Kernel32.CONSOLE_SCREEN_BUFFER_INFO bufferInfo = GetBufferInfo(throwOnNoConsole: false, out var succeeded);
			if (!succeeded)
			{
				return ConsoleColor.Black;
			}
			return ColorAttributeToConsoleColor((Interop.Kernel32.Color)(bufferInfo.wAttributes & 0xF0));
		}
		set
		{
			Interop.Kernel32.Color color = ConsoleColorToColorAttribute(value, isBackground: true);
			Interop.Kernel32.CONSOLE_SCREEN_BUFFER_INFO bufferInfo = GetBufferInfo(throwOnNoConsole: false, out var succeeded);
			if (succeeded)
			{
				short wAttributes = bufferInfo.wAttributes;
				wAttributes &= -241;
				wAttributes = (short)((ushort)wAttributes | (ushort)color);
				Interop.Kernel32.SetConsoleTextAttribute(OutputHandle, wAttributes);
			}
		}
	}

	public static ConsoleColor ForegroundColor
	{
		get
		{
			Interop.Kernel32.CONSOLE_SCREEN_BUFFER_INFO bufferInfo = GetBufferInfo(throwOnNoConsole: false, out var succeeded);
			if (!succeeded)
			{
				return ConsoleColor.Gray;
			}
			return ColorAttributeToConsoleColor((Interop.Kernel32.Color)(bufferInfo.wAttributes & 0xF));
		}
		set
		{
			Interop.Kernel32.Color color = ConsoleColorToColorAttribute(value, isBackground: false);
			Interop.Kernel32.CONSOLE_SCREEN_BUFFER_INFO bufferInfo = GetBufferInfo(throwOnNoConsole: false, out var succeeded);
			if (succeeded)
			{
				short wAttributes = bufferInfo.wAttributes;
				wAttributes &= -16;
				wAttributes = (short)((ushort)wAttributes | (ushort)color);
				Interop.Kernel32.SetConsoleTextAttribute(OutputHandle, wAttributes);
			}
		}
	}

	public static int CursorSize
	{
		get
		{
			if (!Interop.Kernel32.GetConsoleCursorInfo(OutputHandle, out var cci))
			{
				throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
			}
			return cci.dwSize;
		}
		set
		{
			if (value < 1 || value > 100)
			{
				throw new ArgumentOutOfRangeException("value", value, SR.ArgumentOutOfRange_CursorSize);
			}
			if (!Interop.Kernel32.GetConsoleCursorInfo(OutputHandle, out var cci))
			{
				throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
			}
			cci.dwSize = value;
			if (!Interop.Kernel32.SetConsoleCursorInfo(OutputHandle, ref cci))
			{
				throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
			}
		}
	}

	public static bool CursorVisible
	{
		get
		{
			if (!Interop.Kernel32.GetConsoleCursorInfo(OutputHandle, out var cci))
			{
				throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
			}
			return cci.bVisible != Interop.BOOL.FALSE;
		}
		set
		{
			if (!Interop.Kernel32.GetConsoleCursorInfo(OutputHandle, out var cci))
			{
				throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
			}
			cci.bVisible = (value ? Interop.BOOL.TRUE : Interop.BOOL.FALSE);
			if (!Interop.Kernel32.SetConsoleCursorInfo(OutputHandle, ref cci))
			{
				throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
			}
		}
	}

	public unsafe static string Title
	{
		get
		{
			Span<char> initialBuffer = stackalloc char[256];
			ValueStringBuilder valueStringBuilder = new ValueStringBuilder(initialBuffer);
			uint num;
			while (true)
			{
				num = 0u;
				fixed (char* title = valueStringBuilder)
				{
					num = Interop.Kernel32.GetConsoleTitleW(title, (uint)valueStringBuilder.Capacity);
				}
				if (num == 0)
				{
					int lastPInvokeError = Marshal.GetLastPInvokeError();
					switch (lastPInvokeError)
					{
					case 122:
						valueStringBuilder.EnsureCapacity(valueStringBuilder.Capacity * 2);
						continue;
					default:
						throw Win32Marshal.GetExceptionForWin32Error(lastPInvokeError, string.Empty);
					case 0:
						break;
					}
					break;
				}
				if (num < valueStringBuilder.Capacity - 1 && (!IsWindows7() || num < valueStringBuilder.Capacity / 2 - 1))
				{
					break;
				}
				valueStringBuilder.EnsureCapacity(valueStringBuilder.Capacity * 2);
			}
			valueStringBuilder.Length = (int)num;
			return valueStringBuilder.ToString();
		}
		set
		{
			if (!Interop.Kernel32.SetConsoleTitle(value))
			{
				throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
			}
		}
	}

	public static int BufferWidth
	{
		get
		{
			return GetBufferInfo().dwSize.X;
		}
		set
		{
			SetBufferSize(value, BufferHeight);
		}
	}

	public static int BufferHeight
	{
		get
		{
			return GetBufferInfo().dwSize.Y;
		}
		set
		{
			SetBufferSize(BufferWidth, value);
		}
	}

	public static int LargestWindowWidth => Interop.Kernel32.GetLargestConsoleWindowSize(OutputHandle).X;

	public static int LargestWindowHeight => Interop.Kernel32.GetLargestConsoleWindowSize(OutputHandle).Y;

	public static int WindowLeft
	{
		get
		{
			return GetBufferInfo().srWindow.Left;
		}
		set
		{
			SetWindowPosition(value, WindowTop);
		}
	}

	public static int WindowTop
	{
		get
		{
			return GetBufferInfo().srWindow.Top;
		}
		set
		{
			SetWindowPosition(WindowLeft, value);
		}
	}

	public static int WindowWidth
	{
		get
		{
			Interop.Kernel32.CONSOLE_SCREEN_BUFFER_INFO bufferInfo = GetBufferInfo();
			return bufferInfo.srWindow.Right - bufferInfo.srWindow.Left + 1;
		}
		set
		{
			SetWindowSize(value, WindowHeight);
		}
	}

	public static int WindowHeight
	{
		get
		{
			Interop.Kernel32.CONSOLE_SCREEN_BUFFER_INFO bufferInfo = GetBufferInfo();
			return bufferInfo.srWindow.Bottom - bufferInfo.srWindow.Top + 1;
		}
		set
		{
			SetWindowSize(WindowWidth, value);
		}
	}

	internal static void EnsureConsoleInitialized()
	{
	}

	private static bool IsWindows7()
	{
		Version version = Environment.OSVersion.Version;
		if (version.Major == 6)
		{
			return version.Minor == 1;
		}
		return false;
	}

	public static Stream OpenStandardInput()
	{
		return GetStandardFile(-10, FileAccess.Read, Console.InputEncoding.CodePage != 1200 || Console.IsInputRedirected);
	}

	public static Stream OpenStandardOutput()
	{
		return GetStandardFile(-11, FileAccess.Write, Console.OutputEncoding.CodePage != 1200 || Console.IsOutputRedirected);
	}

	public static Stream OpenStandardError()
	{
		return GetStandardFile(-12, FileAccess.Write, Console.OutputEncoding.CodePage != 1200 || Console.IsErrorRedirected);
	}

	private static Stream GetStandardFile(int handleType, FileAccess access, bool useFileAPIs)
	{
		nint stdHandle = Interop.Kernel32.GetStdHandle(handleType);
		if (stdHandle == IntPtr.Zero || stdHandle == InvalidHandleValue || (access != FileAccess.Read && !ConsoleHandleIsWritable(stdHandle)))
		{
			return Stream.Null;
		}
		return new WindowsConsoleStream(stdHandle, access, useFileAPIs);
	}

	private unsafe static bool ConsoleHandleIsWritable(nint outErrHandle)
	{
		byte b = 65;
		int numBytesWritten;
		return Interop.Kernel32.WriteFile(outErrHandle, &b, 0, out numBytesWritten, IntPtr.Zero) != 0;
	}

	public static void SetConsoleInputEncoding(Encoding enc)
	{
		if (enc.CodePage != 1200 && !Interop.Kernel32.SetConsoleCP(enc.CodePage))
		{
			HandleSetConsoleEncodingError(Marshal.GetLastPInvokeError());
		}
	}

	public static void SetConsoleOutputEncoding(Encoding enc)
	{
		if (enc.CodePage != 1200 && !Interop.Kernel32.SetConsoleOutputCP(enc.CodePage))
		{
			HandleSetConsoleEncodingError(Marshal.GetLastPInvokeError());
		}
	}

	private static void HandleSetConsoleEncodingError(int lastError)
	{
		if (lastError == 6 || lastError == 12)
		{
			return;
		}
		throw Win32Marshal.GetExceptionForWin32Error(lastError);
	}

	public static bool IsInputRedirectedCore()
	{
		return IsHandleRedirected(InputHandle);
	}

	public static bool IsOutputRedirectedCore()
	{
		return IsHandleRedirected(OutputHandle);
	}

	public static bool IsErrorRedirectedCore()
	{
		return IsHandleRedirected(ErrorHandle);
	}

	private static bool IsHandleRedirected(nint handle)
	{
		if ((Interop.Kernel32.GetFileType(handle) & 2) != 2)
		{
			return true;
		}
		return !Interop.Kernel32.IsGetConsoleModeCallSuccessful(handle);
	}

	internal static TextReader GetOrCreateReader()
	{
		Stream stream = OpenStandardInput();
		return SyncTextReader.GetSynchronizedTextReader((stream == Stream.Null) ? StreamReader.Null : new StreamReader(stream, new ConsoleEncoding(Console.InputEncoding), detectEncodingFromByteOrderMarks: false, 4096, leaveOpen: true));
	}

	private static bool IsReadKeyEvent(ref Interop.INPUT_RECORD ir)
	{
		if (ir.EventType != 1)
		{
			return false;
		}
		if (ir.keyEvent.bKeyDown == Interop.BOOL.FALSE)
		{
			if (ir.keyEvent.wVirtualKeyCode == 18)
			{
				return ir.keyEvent.uChar != '\0';
			}
			return false;
		}
		ushort wVirtualKeyCode = ir.keyEvent.wVirtualKeyCode;
		if (wVirtualKeyCode >= 16 && wVirtualKeyCode <= 18)
		{
			return false;
		}
		if ((wVirtualKeyCode == 20 || (uint)(wVirtualKeyCode - 144) <= 1u) ? true : false)
		{
			return false;
		}
		ControlKeyState dwControlKeyState = (ControlKeyState)ir.keyEvent.dwControlKeyState;
		if ((dwControlKeyState & (ControlKeyState.RightAltPressed | ControlKeyState.LeftAltPressed)) != 0)
		{
			ConsoleKey consoleKey = (ConsoleKey)wVirtualKeyCode;
			if (consoleKey >= ConsoleKey.NumPad0 && consoleKey <= ConsoleKey.NumPad9)
			{
				return false;
			}
			if ((dwControlKeyState & ControlKeyState.EnhancedKey) == 0)
			{
				if ((consoleKey == ConsoleKey.Clear || consoleKey == ConsoleKey.Insert) ? true : false)
				{
					return false;
				}
				if (consoleKey >= ConsoleKey.PageUp && consoleKey <= ConsoleKey.DownArrow)
				{
					return false;
				}
			}
		}
		return true;
	}

	public static ConsoleKeyInfo ReadKey(bool intercept)
	{
		Interop.INPUT_RECORD buffer;
		lock (s_readKeySyncObject)
		{
			if (_cachedInputRecord.EventType == 1)
			{
				buffer = _cachedInputRecord;
				if (_cachedInputRecord.keyEvent.wRepeatCount == 0)
				{
					_cachedInputRecord.EventType = 0;
				}
				else
				{
					_cachedInputRecord.keyEvent.wRepeatCount--;
				}
			}
			else
			{
				int numEventsRead;
				do
				{
					if (!Interop.Kernel32.ReadConsoleInput(InputHandle, out buffer, 1, out numEventsRead))
					{
						throw new InvalidOperationException(SR.InvalidOperation_ConsoleReadKeyOnFile);
					}
				}
				while (numEventsRead == 0 || !IsReadKeyEvent(ref buffer));
				if (buffer.keyEvent.wRepeatCount > 1)
				{
					buffer.keyEvent.wRepeatCount--;
					_cachedInputRecord = buffer;
				}
			}
		}
		uint dwControlKeyState = buffer.keyEvent.dwControlKeyState;
		bool shift = (dwControlKeyState & 0x10) != 0;
		bool alt = (dwControlKeyState & 3) != 0;
		bool control = (dwControlKeyState & 0xC) != 0;
		ConsoleKeyInfo result = new ConsoleKeyInfo(buffer.keyEvent.uChar, (ConsoleKey)buffer.keyEvent.wVirtualKeyCode, shift, alt, control);
		if (!intercept)
		{
			Console.Write(buffer.keyEvent.uChar);
		}
		return result;
	}

	public static void ResetColor()
	{
		if (!_haveReadDefaultColors)
		{
			GetBufferInfo(throwOnNoConsole: false, out var succeeded);
			if (!succeeded)
			{
				return;
			}
		}
		Interop.Kernel32.SetConsoleTextAttribute(OutputHandle, _defaultColors);
	}

	public static (int Left, int Top) GetCursorPosition()
	{
		Interop.Kernel32.CONSOLE_SCREEN_BUFFER_INFO bufferInfo = GetBufferInfo();
		return (Left: bufferInfo.dwCursorPosition.X, Top: bufferInfo.dwCursorPosition.Y);
	}

	public static void Beep()
	{
		if (!Console.IsOutputRedirected)
		{
			Span<byte> span = stackalloc byte[10];
			span = ((!Console.OutputEncoding.TryGetBytes("\a", span, out var bytesWritten)) ? ((Span<byte>)Console.OutputEncoding.GetBytes("\a")) : span.Slice(0, bytesWritten));
			if (WindowsConsoleStream.WriteFileNative(OutputHandle, span, Console.OutputEncoding.CodePage != 1200) == 0)
			{
				return;
			}
		}
		Interop.Kernel32.Beep(800, 200);
	}

	public static void Beep(int frequency, int duration)
	{
		if (frequency < 37 || frequency > 32767)
		{
			throw new ArgumentOutOfRangeException("frequency", frequency, SR.Format(SR.ArgumentOutOfRange_BeepFrequency, 37, 32767));
		}
		ArgumentOutOfRangeException.ThrowIfNegativeOrZero(duration, "duration");
		Interop.Kernel32.Beep(frequency, duration);
	}

	public unsafe static void MoveBufferArea(int sourceLeft, int sourceTop, int sourceWidth, int sourceHeight, int targetLeft, int targetTop, char sourceChar, ConsoleColor sourceForeColor, ConsoleColor sourceBackColor)
	{
		if (sourceForeColor < ConsoleColor.Black || sourceForeColor > ConsoleColor.White)
		{
			throw new ArgumentException(SR.Arg_InvalidConsoleColor, "sourceForeColor");
		}
		if (sourceBackColor < ConsoleColor.Black || sourceBackColor > ConsoleColor.White)
		{
			throw new ArgumentException(SR.Arg_InvalidConsoleColor, "sourceBackColor");
		}
		Interop.Kernel32.COORD dwSize = GetBufferInfo().dwSize;
		if (sourceLeft < 0 || sourceLeft > dwSize.X)
		{
			throw new ArgumentOutOfRangeException("sourceLeft", sourceLeft, SR.ArgumentOutOfRange_ConsoleBufferBoundaries);
		}
		if (sourceTop < 0 || sourceTop > dwSize.Y)
		{
			throw new ArgumentOutOfRangeException("sourceTop", sourceTop, SR.ArgumentOutOfRange_ConsoleBufferBoundaries);
		}
		if (sourceWidth < 0 || sourceWidth > dwSize.X - sourceLeft)
		{
			throw new ArgumentOutOfRangeException("sourceWidth", sourceWidth, SR.ArgumentOutOfRange_ConsoleBufferBoundaries);
		}
		if (sourceHeight < 0 || sourceTop > dwSize.Y - sourceHeight)
		{
			throw new ArgumentOutOfRangeException("sourceHeight", sourceHeight, SR.ArgumentOutOfRange_ConsoleBufferBoundaries);
		}
		if (targetLeft < 0 || targetLeft > dwSize.X)
		{
			throw new ArgumentOutOfRangeException("targetLeft", targetLeft, SR.ArgumentOutOfRange_ConsoleBufferBoundaries);
		}
		if (targetTop < 0 || targetTop > dwSize.Y)
		{
			throw new ArgumentOutOfRangeException("targetTop", targetTop, SR.ArgumentOutOfRange_ConsoleBufferBoundaries);
		}
		if (sourceWidth == 0 || sourceHeight == 0)
		{
			return;
		}
		Interop.Kernel32.CHAR_INFO[] array = new Interop.Kernel32.CHAR_INFO[sourceWidth * sourceHeight];
		dwSize.X = (short)sourceWidth;
		dwSize.Y = (short)sourceHeight;
		Interop.Kernel32.COORD bufferCoord = default;
		Interop.Kernel32.SMALL_RECT readRegion = new Interop.Kernel32.SMALL_RECT
		{
			Left = (short)sourceLeft,
			Right = (short)(sourceLeft + sourceWidth - 1),
			Top = (short)sourceTop,
			Bottom = (short)(sourceTop + sourceHeight - 1)
		};
		bool flag;
		fixed (Interop.Kernel32.CHAR_INFO* pBuffer = array)
		{
			flag = Interop.Kernel32.ReadConsoleOutput(OutputHandle, pBuffer, dwSize, bufferCoord, ref readRegion);
		}
		if (!flag)
		{
			throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
		}
		Interop.Kernel32.COORD cOORD = new Interop.Kernel32.COORD
		{
			X = (short)sourceLeft
		};
		short wColorAttribute = (short)(ConsoleColorToColorAttribute(sourceBackColor, isBackground: true) | ConsoleColorToColorAttribute(sourceForeColor, isBackground: false));
		for (int i = sourceTop; i < sourceTop + sourceHeight; i++)
		{
			cOORD.Y = (short)i;
			if (!Interop.Kernel32.FillConsoleOutputCharacter(OutputHandle, sourceChar, sourceWidth, cOORD, out var pNumCharsWritten))
			{
				throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
			}
			if (!Interop.Kernel32.FillConsoleOutputAttribute(OutputHandle, wColorAttribute, sourceWidth, cOORD, out pNumCharsWritten))
			{
				throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
			}
		}
		Interop.Kernel32.SMALL_RECT writeRegion = new Interop.Kernel32.SMALL_RECT
		{
			Left = (short)targetLeft,
			Right = (short)(targetLeft + sourceWidth),
			Top = (short)targetTop,
			Bottom = (short)(targetTop + sourceHeight)
		};
		fixed (Interop.Kernel32.CHAR_INFO* buffer = array)
		{
			Interop.Kernel32.WriteConsoleOutput(OutputHandle, buffer, dwSize, bufferCoord, ref writeRegion);
		}
	}

	public static void Clear()
	{
		Interop.Kernel32.COORD cOORD = default;
		nint outputHandle = OutputHandle;
		if (outputHandle == InvalidHandleValue)
		{
			throw new IOException(SR.IO_NoConsole);
		}
		Interop.Kernel32.CONSOLE_SCREEN_BUFFER_INFO bufferInfo = GetBufferInfo();
		int num = bufferInfo.dwSize.X * bufferInfo.dwSize.Y;
		if (!Interop.Kernel32.FillConsoleOutputCharacter(outputHandle, ' ', num, cOORD, out var pNumCharsWritten))
		{
			throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
		}
		if (!Interop.Kernel32.FillConsoleOutputAttribute(outputHandle, bufferInfo.wAttributes, num, cOORD, out pNumCharsWritten))
		{
			throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
		}
		if (!Interop.Kernel32.SetConsoleCursorPosition(outputHandle, cOORD))
		{
			throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
		}
	}

	public static void SetCursorPosition(int left, int top)
	{
		if (!Interop.Kernel32.SetConsoleCursorPosition(OutputHandle, new Interop.Kernel32.COORD
		{
			X = (short)left,
			Y = (short)top
		}))
		{
			int lastPInvokeError = Marshal.GetLastPInvokeError();
			Interop.Kernel32.CONSOLE_SCREEN_BUFFER_INFO bufferInfo = GetBufferInfo();
			if (left >= bufferInfo.dwSize.X)
			{
				throw new ArgumentOutOfRangeException("left", left, SR.ArgumentOutOfRange_ConsoleBufferBoundaries);
			}
			if (top >= bufferInfo.dwSize.Y)
			{
				throw new ArgumentOutOfRangeException("top", top, SR.ArgumentOutOfRange_ConsoleBufferBoundaries);
			}
			throw Win32Marshal.GetExceptionForWin32Error(lastPInvokeError);
		}
	}

	public static void SetBufferSize(int width, int height)
	{
		Interop.Kernel32.SMALL_RECT srWindow = GetBufferInfo().srWindow;
		if (width < srWindow.Right + 1 || width >= 32767)
		{
			throw new ArgumentOutOfRangeException("width", width, SR.ArgumentOutOfRange_ConsoleBufferLessThanWindowSize);
		}
		if (height < srWindow.Bottom + 1 || height >= 32767)
		{
			throw new ArgumentOutOfRangeException("height", height, SR.ArgumentOutOfRange_ConsoleBufferLessThanWindowSize);
		}
		if (!Interop.Kernel32.SetConsoleScreenBufferSize(size: new Interop.Kernel32.COORD
		{
			X = (short)width,
			Y = (short)height
		}, hConsoleOutput: OutputHandle))
		{
			throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
		}
	}

	public unsafe static void SetWindowPosition(int left, int top)
	{
		Interop.Kernel32.CONSOLE_SCREEN_BUFFER_INFO bufferInfo = GetBufferInfo();
		Interop.Kernel32.SMALL_RECT srWindow = bufferInfo.srWindow;
		int num = left + srWindow.Right - srWindow.Left;
		if (left < 0 || num > bufferInfo.dwSize.X - 1 || num < left)
		{
			throw new ArgumentOutOfRangeException("left", left, SR.ArgumentOutOfRange_ConsoleWindowPos);
		}
		int num2 = top + srWindow.Bottom - srWindow.Top;
		if (top < 0 || num2 > bufferInfo.dwSize.Y - 1 || num2 < top)
		{
			throw new ArgumentOutOfRangeException("top", top, SR.ArgumentOutOfRange_ConsoleWindowPos);
		}
		srWindow.Bottom = (short)num2;
		srWindow.Right = (short)num;
		srWindow.Left = (short)left;
		srWindow.Top = (short)top;
		if (!Interop.Kernel32.SetConsoleWindowInfo(OutputHandle, absolute: true, &srWindow))
		{
			throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
		}
	}

	public unsafe static void SetWindowSize(int width, int height)
	{
		if (Console.IsOutputRedirected)
		{
			throw new IOException(SR.InvalidOperation_SetWindowSize);
		}
		ArgumentOutOfRangeException.ThrowIfNegativeOrZero(width, "width");
		ArgumentOutOfRangeException.ThrowIfNegativeOrZero(height, "height");
		Interop.Kernel32.CONSOLE_SCREEN_BUFFER_INFO bufferInfo = GetBufferInfo();
		bool flag = false;
		Interop.Kernel32.COORD size = new Interop.Kernel32.COORD
		{
			X = bufferInfo.dwSize.X,
			Y = bufferInfo.dwSize.Y
		};
		if (bufferInfo.dwSize.X < bufferInfo.srWindow.Left + width)
		{
			if (bufferInfo.srWindow.Left >= 32767 - width)
			{
				throw new ArgumentOutOfRangeException("width", SR.Format(SR.ArgumentOutOfRange_ConsoleWindowBufferSize, 32767 - width));
			}
			size.X = (short)(bufferInfo.srWindow.Left + width);
			flag = true;
		}
		if (bufferInfo.dwSize.Y < bufferInfo.srWindow.Top + height)
		{
			if (bufferInfo.srWindow.Top >= 32767 - height)
			{
				throw new ArgumentOutOfRangeException("height", SR.Format(SR.ArgumentOutOfRange_ConsoleWindowBufferSize, 32767 - height));
			}
			size.Y = (short)(bufferInfo.srWindow.Top + height);
			flag = true;
		}
		if (flag && !Interop.Kernel32.SetConsoleScreenBufferSize(OutputHandle, size))
		{
			throw Win32Marshal.GetExceptionForWin32Error(Marshal.GetLastPInvokeError());
		}
		Interop.Kernel32.SMALL_RECT srWindow = bufferInfo.srWindow;
		srWindow.Bottom = (short)(srWindow.Top + height - 1);
		srWindow.Right = (short)(srWindow.Left + width - 1);
		if (!Interop.Kernel32.SetConsoleWindowInfo(OutputHandle, absolute: true, &srWindow))
		{
			int lastPInvokeError = Marshal.GetLastPInvokeError();
			if (flag)
			{
				Interop.Kernel32.SetConsoleScreenBufferSize(OutputHandle, bufferInfo.dwSize);
			}
			Interop.Kernel32.COORD largestConsoleWindowSize = Interop.Kernel32.GetLargestConsoleWindowSize(OutputHandle);
			if (width > largestConsoleWindowSize.X)
			{
				throw new ArgumentOutOfRangeException("width", width, SR.Format(SR.ArgumentOutOfRange_ConsoleWindowSize_Size, largestConsoleWindowSize.X));
			}
			if (height > largestConsoleWindowSize.Y)
			{
				throw new ArgumentOutOfRangeException("height", height, SR.Format(SR.ArgumentOutOfRange_ConsoleWindowSize_Size, largestConsoleWindowSize.Y));
			}
			throw Win32Marshal.GetExceptionForWin32Error(lastPInvokeError);
		}
	}

	private static Interop.Kernel32.Color ConsoleColorToColorAttribute(ConsoleColor color, bool isBackground)
	{
		if ((color & (ConsoleColor)(-16)) != 0)
		{
			throw new ArgumentException(SR.Arg_InvalidConsoleColor);
		}
		Interop.Kernel32.Color color2 = (Interop.Kernel32.Color)color;
		if (isBackground)
		{
			color2 = (Interop.Kernel32.Color)((int)color2 << 4);
		}
		return color2;
	}

	private static ConsoleColor ColorAttributeToConsoleColor(Interop.Kernel32.Color c)
	{
		if ((c & Interop.Kernel32.Color.BackgroundMask) != 0)
		{
			c = (Interop.Kernel32.Color)((int)c >> 4);
		}
		return (ConsoleColor)c;
	}

	private static Interop.Kernel32.CONSOLE_SCREEN_BUFFER_INFO GetBufferInfo()
	{
		bool succeeded;
		return GetBufferInfo(throwOnNoConsole: true, out succeeded);
	}

	private static Interop.Kernel32.CONSOLE_SCREEN_BUFFER_INFO GetBufferInfo(bool throwOnNoConsole, out bool succeeded)
	{
		succeeded = false;
		nint outputHandle = OutputHandle;
		if (outputHandle == InvalidHandleValue)
		{
			if (throwOnNoConsole)
			{
				throw new IOException(SR.IO_NoConsole);
			}
			return default;
		}
		if (!Interop.Kernel32.GetConsoleScreenBufferInfo(outputHandle, out var lpConsoleScreenBufferInfo) && !Interop.Kernel32.GetConsoleScreenBufferInfo(ErrorHandle, out lpConsoleScreenBufferInfo) && !Interop.Kernel32.GetConsoleScreenBufferInfo(InputHandle, out lpConsoleScreenBufferInfo))
		{
			int lastPInvokeError = Marshal.GetLastPInvokeError();
			if (lastPInvokeError == 6 && !throwOnNoConsole)
			{
				return default;
			}
			throw Win32Marshal.GetExceptionForWin32Error(lastPInvokeError);
		}
		if (!_haveReadDefaultColors)
		{
			_defaultColors = (byte)(lpConsoleScreenBufferInfo.wAttributes & 0xFF);
			_haveReadDefaultColors = true;
		}
		succeeded = true;
		return lpConsoleScreenBufferInfo;
	}
}
