using System.CodeDom.Compiler;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.Marshalling;

internal static class Interop
{
	internal static class Kernel32
	{
		[StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
		private struct CPINFOEXW
		{
			internal uint MaxCharSize;

			internal unsafe fixed byte DefaultChar[2];

			internal unsafe fixed byte LeadByte[12];

			internal char UnicodeDefaultChar;

			internal uint CodePage;

			internal unsafe fixed char CodePageName[260];
		}

		internal struct CONSOLE_CURSOR_INFO
		{
			internal int dwSize;

			internal BOOL bVisible;
		}

		internal struct CONSOLE_SCREEN_BUFFER_INFO
		{
			internal COORD dwSize;

			internal COORD dwCursorPosition;

			internal short wAttributes;

			internal SMALL_RECT srWindow;

			internal COORD dwMaximumWindowSize;
		}

		internal struct COORD
		{
			internal short X;

			internal short Y;
		}

		internal struct SMALL_RECT
		{
			internal short Left;

			internal short Top;

			internal short Right;

			internal short Bottom;
		}

		internal enum Color : short
		{
			Black = 0,
			ForegroundBlue = 1,
			ForegroundGreen = 2,
			ForegroundRed = 4,
			ForegroundYellow = 6,
			ForegroundIntensity = 8,
			BackgroundBlue = 16,
			BackgroundGreen = 32,
			BackgroundRed = 64,
			BackgroundYellow = 96,
			BackgroundIntensity = 128,
			ForegroundMask = 15,
			BackgroundMask = 240,
			ColorMask = 255
		}

		internal struct CHAR_INFO
		{
			private ushort charData;

			private short attributes;
		}

		[DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
		[LibraryImport("kernel32.dll", EntryPoint = "GetCPInfoExW", StringMarshalling = StringMarshalling.Utf16)]
		private unsafe static extern BOOL GetCPInfoExW(uint CodePage, uint dwFlags, CPINFOEXW* lpCPInfoEx);

		internal unsafe static int GetLeadByteRanges(int codePage, byte[] leadByteRanges)
		{
			int num = 0;
			Unsafe.SkipInit(out CPINFOEXW cPINFOEXW);
			if (GetCPInfoExW((uint)codePage, 0u, &cPINFOEXW) != BOOL.FALSE)
			{
				for (int i = 0; i < 10 && leadByteRanges[i] != 0; i += 2)
				{
					leadByteRanges[i] = cPINFOEXW.LeadByte[i];
					leadByteRanges[i + 1] = cPINFOEXW.LeadByte[i + 1];
					num++;
				}
			}
			return num;
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal static bool Beep(int frequency, int duration)
		{
			Marshal.SetLastSystemError(0);
			int num = __PInvoke(frequency, duration);
			int lastSystemError = Marshal.GetLastSystemError();
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "Beep", ExactSpelling = true)]
			static extern int __PInvoke(int __frequency_native, int __duration_native);
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal unsafe static bool GetConsoleCursorInfo(nint hConsoleOutput, out CONSOLE_CURSOR_INFO cci)
		{
			cci = default;
			int num;
			int lastSystemError;
			fixed (CONSOLE_CURSOR_INFO* _cci_native = &cci)
			{
				Marshal.SetLastSystemError(0);
				num = __PInvoke(hConsoleOutput, _cci_native);
				lastSystemError = Marshal.GetLastSystemError();
			}
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "GetConsoleCursorInfo", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __hConsoleOutput_native, CONSOLE_CURSOR_INFO* __cci_native);
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal unsafe static bool SetConsoleCursorInfo(nint hConsoleOutput, ref CONSOLE_CURSOR_INFO cci)
		{
			int num;
			int lastSystemError;
			fixed (CONSOLE_CURSOR_INFO* _cci_native = &cci)
			{
				Marshal.SetLastSystemError(0);
				num = __PInvoke(hConsoleOutput, _cci_native);
				lastSystemError = Marshal.GetLastSystemError();
			}
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "SetConsoleCursorInfo", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __hConsoleOutput_native, CONSOLE_CURSOR_INFO* __cci_native);
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal unsafe static bool FillConsoleOutputAttribute(nint hConsoleOutput, short wColorAttribute, int numCells, COORD startCoord, out int pNumBytesWritten)
		{
			pNumBytesWritten = 0;
			int num;
			int lastSystemError;
			fixed (int* _pNumBytesWritten_native = &pNumBytesWritten)
			{
				Marshal.SetLastSystemError(0);
				num = __PInvoke(hConsoleOutput, wColorAttribute, numCells, startCoord, _pNumBytesWritten_native);
				lastSystemError = Marshal.GetLastSystemError();
			}
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "FillConsoleOutputAttribute", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __hConsoleOutput_native, short __wColorAttribute_native, int __numCells_native, COORD __startCoord_native, int* __pNumBytesWritten_native);
		}

		[LibraryImport("kernel32.dll", EntryPoint = "FillConsoleOutputCharacterW", SetLastError = true, StringMarshalling = StringMarshalling.Utf16)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal unsafe static bool FillConsoleOutputCharacter(nint hConsoleOutput, char character, int nLength, COORD dwWriteCoord, out int pNumCharsWritten)
		{
			pNumCharsWritten = 0;
			int num;
			int lastSystemError;
			fixed (int* _pNumCharsWritten_native = &pNumCharsWritten)
			{
				Marshal.SetLastSystemError(0);
				num = __PInvoke(hConsoleOutput, character, nLength, dwWriteCoord, _pNumCharsWritten_native);
				lastSystemError = Marshal.GetLastSystemError();
			}
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "FillConsoleOutputCharacterW", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __hConsoleOutput_native, char __character_native, int __nLength_native, COORD __dwWriteCoord_native, int* __pNumCharsWritten_native);
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal unsafe static bool GetConsoleScreenBufferInfo(nint hConsoleOutput, out CONSOLE_SCREEN_BUFFER_INFO lpConsoleScreenBufferInfo)
		{
			lpConsoleScreenBufferInfo = default;
			int num;
			int lastSystemError;
			fixed (CONSOLE_SCREEN_BUFFER_INFO* _lpConsoleScreenBufferInfo_native = &lpConsoleScreenBufferInfo)
			{
				Marshal.SetLastSystemError(0);
				num = __PInvoke(hConsoleOutput, _lpConsoleScreenBufferInfo_native);
				lastSystemError = Marshal.GetLastSystemError();
			}
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "GetConsoleScreenBufferInfo", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __hConsoleOutput_native, CONSOLE_SCREEN_BUFFER_INFO* __lpConsoleScreenBufferInfo_native);
		}

		[DllImport("kernel32.dll", ExactSpelling = true)]
		[LibraryImport("kernel32.dll")]
		internal static extern uint GetConsoleCP();

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		internal unsafe static uint GetConsoleTitleW(char* title, uint nSize)
		{
			Marshal.SetLastSystemError(0);
			uint result = __PInvoke(title, nSize);
			Marshal.SetLastPInvokeError(Marshal.GetLastSystemError());
			return result;
			[DllImport("kernel32.dll", EntryPoint = "GetConsoleTitleW", ExactSpelling = true)]
			unsafe static extern uint __PInvoke(char* __title_native, uint __nSize_native);
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal unsafe static bool GetConsoleMode(nint handle, out int mode)
		{
			mode = 0;
			int num;
			int lastSystemError;
			fixed (int* _mode_native = &mode)
			{
				Marshal.SetLastSystemError(0);
				num = __PInvoke(handle, _mode_native);
				lastSystemError = Marshal.GetLastSystemError();
			}
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "GetConsoleMode", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __handle_native, int* __mode_native);
		}

		internal static bool IsGetConsoleModeCallSuccessful(nint handle)
		{
			int mode;
			return GetConsoleMode(handle, out mode);
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal static bool SetConsoleMode(nint handle, int mode)
		{
			Marshal.SetLastSystemError(0);
			int num = __PInvoke(handle, mode);
			int lastSystemError = Marshal.GetLastSystemError();
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "SetConsoleMode", ExactSpelling = true)]
			static extern int __PInvoke(nint __handle_native, int __mode_native);
		}

		[DllImport("kernel32.dll", ExactSpelling = true)]
		[LibraryImport("kernel32.dll")]
		internal static extern uint GetConsoleOutputCP();

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		internal static COORD GetLargestConsoleWindowSize(nint hConsoleOutput)
		{
			Marshal.SetLastSystemError(0);
			COORD result = __PInvoke(hConsoleOutput);
			Marshal.SetLastPInvokeError(Marshal.GetLastSystemError());
			return result;
			[DllImport("kernel32.dll", EntryPoint = "GetLargestConsoleWindowSize", ExactSpelling = true)]
			static extern COORD __PInvoke(nint __hConsoleOutput_native);
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		internal static uint GetFileType(nint hFile)
		{
			Marshal.SetLastSystemError(0);
			uint result = __PInvoke(hFile);
			Marshal.SetLastPInvokeError(Marshal.GetLastSystemError());
			return result;
			[DllImport("kernel32.dll", EntryPoint = "GetFileType", ExactSpelling = true)]
			static extern uint __PInvoke(nint __hFile_native);
		}

		[DllImport("kernel32.dll", ExactSpelling = true)]
		[LibraryImport("kernel32.dll")]
		[SuppressGCTransition]
		internal static extern nint GetStdHandle(int nStdHandle);

		[DllImport("kernel32.dll", ExactSpelling = true)]
		[LibraryImport("kernel32.dll")]
		internal unsafe static extern int MultiByteToWideChar(uint CodePage, uint dwFlags, byte* lpMultiByteStr, int cbMultiByte, char* lpWideCharStr, int cchWideChar);

		[LibraryImport("kernel32.dll", EntryPoint = "PeekConsoleInputW", SetLastError = true, StringMarshalling = StringMarshalling.Utf16)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal unsafe static bool PeekConsoleInput(nint hConsoleInput, out INPUT_RECORD buffer, int numInputRecords_UseOne, out int numEventsRead)
		{
			buffer = default;
			numEventsRead = 0;
			int num;
			int lastSystemError;
			fixed (int* _numEventsRead_native = &numEventsRead)
			{
				fixed (INPUT_RECORD* _buffer_native = &buffer)
				{
					Marshal.SetLastSystemError(0);
					num = __PInvoke(hConsoleInput, _buffer_native, numInputRecords_UseOne, _numEventsRead_native);
					lastSystemError = Marshal.GetLastSystemError();
				}
			}
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "PeekConsoleInputW", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __hConsoleInput_native, INPUT_RECORD* __buffer_native, int __numInputRecords_UseOne_native, int* __numEventsRead_native);
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		internal unsafe static int ReadFile(nint handle, byte* bytes, int numBytesToRead, out int numBytesRead, nint mustBeZero)
		{
			numBytesRead = 0;
			int result;
			int lastSystemError;
			fixed (int* _numBytesRead_native = &numBytesRead)
			{
				Marshal.SetLastSystemError(0);
				result = __PInvoke(handle, bytes, numBytesToRead, _numBytesRead_native, mustBeZero);
				lastSystemError = Marshal.GetLastSystemError();
			}
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "ReadFile", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __handle_native, byte* __bytes_native, int __numBytesToRead_native, int* __numBytesRead_native, nint __mustBeZero_native);
		}

		[LibraryImport("kernel32.dll", EntryPoint = "ReadConsoleW", SetLastError = true, StringMarshalling = StringMarshalling.Utf16)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal unsafe static bool ReadConsole(nint hConsoleInput, byte* lpBuffer, int nNumberOfCharsToRead, out int lpNumberOfCharsRead, nint pInputControl)
		{
			lpNumberOfCharsRead = 0;
			int num;
			int lastSystemError;
			fixed (int* _lpNumberOfCharsRead_native = &lpNumberOfCharsRead)
			{
				Marshal.SetLastSystemError(0);
				num = __PInvoke(hConsoleInput, lpBuffer, nNumberOfCharsToRead, _lpNumberOfCharsRead_native, pInputControl);
				lastSystemError = Marshal.GetLastSystemError();
			}
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "ReadConsoleW", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __hConsoleInput_native, byte* __lpBuffer_native, int __nNumberOfCharsToRead_native, int* __lpNumberOfCharsRead_native, nint __pInputControl_native);
		}

		[LibraryImport("kernel32.dll", EntryPoint = "ReadConsoleInputW", SetLastError = true, StringMarshalling = StringMarshalling.Utf16)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal unsafe static bool ReadConsoleInput(nint hConsoleInput, out INPUT_RECORD buffer, int numInputRecords_UseOne, out int numEventsRead)
		{
			buffer = default;
			numEventsRead = 0;
			int num;
			int lastSystemError;
			fixed (int* _numEventsRead_native = &numEventsRead)
			{
				fixed (INPUT_RECORD* _buffer_native = &buffer)
				{
					Marshal.SetLastSystemError(0);
					num = __PInvoke(hConsoleInput, _buffer_native, numInputRecords_UseOne, _numEventsRead_native);
					lastSystemError = Marshal.GetLastSystemError();
				}
			}
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "ReadConsoleInputW", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __hConsoleInput_native, INPUT_RECORD* __buffer_native, int __numInputRecords_UseOne_native, int* __numEventsRead_native);
		}

		[LibraryImport("kernel32.dll", EntryPoint = "ReadConsoleOutputW", SetLastError = true, StringMarshalling = StringMarshalling.Utf16)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal unsafe static bool ReadConsoleOutput(nint hConsoleOutput, CHAR_INFO* pBuffer, COORD bufferSize, COORD bufferCoord, ref SMALL_RECT readRegion)
		{
			int num;
			int lastSystemError;
			fixed (SMALL_RECT* _readRegion_native = &readRegion)
			{
				Marshal.SetLastSystemError(0);
				num = __PInvoke(hConsoleOutput, pBuffer, bufferSize, bufferCoord, _readRegion_native);
				lastSystemError = Marshal.GetLastSystemError();
			}
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "ReadConsoleOutputW", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __hConsoleOutput_native, CHAR_INFO* __pBuffer_native, COORD __bufferSize_native, COORD __bufferCoord_native, SMALL_RECT* __readRegion_native);
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal static bool SetConsoleCP(int codePage)
		{
			Marshal.SetLastSystemError(0);
			int num = __PInvoke(codePage);
			int lastSystemError = Marshal.GetLastSystemError();
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "SetConsoleCP", ExactSpelling = true)]
			static extern int __PInvoke(int __codePage_native);
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal static bool SetConsoleCursorPosition(nint hConsoleOutput, COORD cursorPosition)
		{
			Marshal.SetLastSystemError(0);
			int num = __PInvoke(hConsoleOutput, cursorPosition);
			int lastSystemError = Marshal.GetLastSystemError();
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "SetConsoleCursorPosition", ExactSpelling = true)]
			static extern int __PInvoke(nint __hConsoleOutput_native, COORD __cursorPosition_native);
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal static bool SetConsoleOutputCP(int codePage)
		{
			Marshal.SetLastSystemError(0);
			int num = __PInvoke(codePage);
			int lastSystemError = Marshal.GetLastSystemError();
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "SetConsoleOutputCP", ExactSpelling = true)]
			static extern int __PInvoke(int __codePage_native);
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal static bool SetConsoleScreenBufferSize(nint hConsoleOutput, COORD size)
		{
			Marshal.SetLastSystemError(0);
			int num = __PInvoke(hConsoleOutput, size);
			int lastSystemError = Marshal.GetLastSystemError();
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "SetConsoleScreenBufferSize", ExactSpelling = true)]
			static extern int __PInvoke(nint __hConsoleOutput_native, COORD __size_native);
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		internal static int SetConsoleTextAttribute(nint hConsoleOutput, short wAttributes)
		{
			Marshal.SetLastSystemError(0);
			int result = __PInvoke(hConsoleOutput, wAttributes);
			Marshal.SetLastPInvokeError(Marshal.GetLastSystemError());
			return result;
			[DllImport("kernel32.dll", EntryPoint = "SetConsoleTextAttribute", ExactSpelling = true)]
			static extern int __PInvoke(nint __hConsoleOutput_native, short __wAttributes_native);
		}

		[LibraryImport("kernel32.dll", EntryPoint = "SetConsoleTitleW", SetLastError = true, StringMarshalling = StringMarshalling.Utf16)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal unsafe static bool SetConsoleTitle(string title)
		{
			int num;
			int lastSystemError;
			fixed (char* ptr = &Utf16StringMarshaller.GetPinnableReference(title))
			{
				void* _title_native = ptr;
				Marshal.SetLastSystemError(0);
				num = __PInvoke((ushort*)_title_native);
				lastSystemError = Marshal.GetLastSystemError();
			}
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "SetConsoleTitleW", ExactSpelling = true)]
			unsafe static extern int __PInvoke(ushort* __title_native);
		}

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal unsafe static bool SetConsoleWindowInfo(nint hConsoleOutput, [MarshalAs(UnmanagedType.Bool)] bool absolute, SMALL_RECT* consoleWindow)
		{
			int _absolute_native = (absolute ? 1 : 0);
			Marshal.SetLastSystemError(0);
			int num = __PInvoke(hConsoleOutput, _absolute_native, consoleWindow);
			int lastSystemError = Marshal.GetLastSystemError();
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "SetConsoleWindowInfo", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __hConsoleOutput_native, int __absolute_native, SMALL_RECT* __consoleWindow_native);
		}

		[DllImport("kernel32.dll", ExactSpelling = true)]
		[LibraryImport("kernel32.dll")]
		internal unsafe static extern int WideCharToMultiByte(uint CodePage, uint dwFlags, char* lpWideCharStr, int cchWideChar, byte* lpMultiByteStr, int cbMultiByte, byte* lpDefaultChar, BOOL* lpUsedDefaultChar);

		[LibraryImport("kernel32.dll", SetLastError = true)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		internal unsafe static int WriteFile(nint handle, byte* bytes, int numBytesToWrite, out int numBytesWritten, nint mustBeZero)
		{
			numBytesWritten = 0;
			int result;
			int lastSystemError;
			fixed (int* _numBytesWritten_native = &numBytesWritten)
			{
				Marshal.SetLastSystemError(0);
				result = __PInvoke(handle, bytes, numBytesToWrite, _numBytesWritten_native, mustBeZero);
				lastSystemError = Marshal.GetLastSystemError();
			}
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "WriteFile", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __handle_native, byte* __bytes_native, int __numBytesToWrite_native, int* __numBytesWritten_native, nint __mustBeZero_native);
		}

		[LibraryImport("kernel32.dll", EntryPoint = "WriteConsoleW", SetLastError = true, StringMarshalling = StringMarshalling.Utf16)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal unsafe static bool WriteConsole(nint hConsoleOutput, byte* lpBuffer, int nNumberOfCharsToWrite, out int lpNumberOfCharsWritten, nint lpReservedMustBeNull)
		{
			lpNumberOfCharsWritten = 0;
			int num;
			int lastSystemError;
			fixed (int* _lpNumberOfCharsWritten_native = &lpNumberOfCharsWritten)
			{
				Marshal.SetLastSystemError(0);
				num = __PInvoke(hConsoleOutput, lpBuffer, nNumberOfCharsToWrite, _lpNumberOfCharsWritten_native, lpReservedMustBeNull);
				lastSystemError = Marshal.GetLastSystemError();
			}
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "WriteConsoleW", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __hConsoleOutput_native, byte* __lpBuffer_native, int __nNumberOfCharsToWrite_native, int* __lpNumberOfCharsWritten_native, nint __lpReservedMustBeNull_native);
		}

		[LibraryImport("kernel32.dll", EntryPoint = "WriteConsoleOutputW", SetLastError = true, StringMarshalling = StringMarshalling.Utf16)]
		[GeneratedCode("Microsoft.Interop.LibraryImportGenerator", "10.0.14.37416")]
		[return: MarshalAs(UnmanagedType.Bool)]
		internal unsafe static bool WriteConsoleOutput(nint hConsoleOutput, CHAR_INFO* buffer, COORD bufferSize, COORD bufferCoord, ref SMALL_RECT writeRegion)
		{
			int num;
			int lastSystemError;
			fixed (SMALL_RECT* _writeRegion_native = &writeRegion)
			{
				Marshal.SetLastSystemError(0);
				num = __PInvoke(hConsoleOutput, buffer, bufferSize, bufferCoord, _writeRegion_native);
				lastSystemError = Marshal.GetLastSystemError();
			}
			bool result = num != 0;
			Marshal.SetLastPInvokeError(lastSystemError);
			return result;
			[DllImport("kernel32.dll", EntryPoint = "WriteConsoleOutputW", ExactSpelling = true)]
			unsafe static extern int __PInvoke(nint __hConsoleOutput_native, CHAR_INFO* __buffer_native, COORD __bufferSize_native, COORD __bufferCoord_native, SMALL_RECT* __writeRegion_native);
		}
	}

	internal enum BOOL
	{
		FALSE,
		TRUE
	}

	internal static class User32
	{
		[DllImport("user32.dll", ExactSpelling = true)]
		[LibraryImport("user32.dll")]
		internal static extern short GetKeyState(int virtualKeyCode);
	}

	[StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
	internal struct KEY_EVENT_RECORD
	{
		internal BOOL bKeyDown;

		internal ushort wRepeatCount;

		internal ushort wVirtualKeyCode;

		internal ushort wVirtualScanCode;

		private ushort _uChar;

		internal uint dwControlKeyState;

		internal char uChar => (char)_uChar;
	}

	[StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
	internal struct INPUT_RECORD
	{
		internal ushort EventType;

		internal KEY_EVENT_RECORD keyEvent;
	}
}
