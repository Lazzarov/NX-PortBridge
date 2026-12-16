// Define PORTBRIDGE only for test builds. The native host must expose the C
// symbols to the runtime's __Internal resolver and enter via the wrapped main.
#if PORTBRIDGE
using System;
using System.Runtime.InteropServices;

public static class PortBridge
{
    [StructLayout(LayoutKind.Sequential)]
    public struct Input
    {
        public ulong Buttons;
        public int LX, LY, RX, RY, Touching, X, Y;
    }

    private const string Native = "__Internal";
    [DllImport(Native, CallingConvention = CallingConvention.Cdecl)]
    public static extern void pb_input(uint frame, ref Input state);
    [DllImport(Native, CallingConvention = CallingConvention.Cdecl)]
    public static extern void pb_presented();
    [DllImport(Native, CallingConvention = CallingConvention.Cdecl)]
    public static extern void pb_progress();
    [DllImport(Native, CallingConvention = CallingConvention.Cdecl)]
    public static extern void pb_pause_watchdog([MarshalAs(UnmanagedType.I1)] bool paused);
    [DllImport(Native, CallingConvention = CallingConvention.Cdecl)]
    public static extern void pb_gpu_time(ulong busyNs, ulong intervalNs);
    [DllImport(Native, CallingConvention = CallingConvention.Cdecl)]
    public static extern void pb_file_error([MarshalAs(UnmanagedType.LPUTF8Str)] string relativePath, int error);
    [DllImport(Native, CallingConvention = CallingConvention.Cdecl)]
    [return: MarshalAs(UnmanagedType.I1)]
    public static extern bool pb_should_stop();
    [DllImport(Native, CallingConvention = CallingConvention.Cdecl)]
    [return: MarshalAs(UnmanagedType.I1)]
    public static extern bool pb_frame_requested();
    [DllImport(Native, CallingConvention = CallingConvention.Cdecl)]
    [return: MarshalAs(UnmanagedType.I1)]
    public static extern bool pb_capture_rgba(IntPtr pixels, uint width, uint height, uint pitch);
    [DllImport(Native, CallingConvention = CallingConvention.Cdecl)]
    public static extern void pb_metric([MarshalAs(UnmanagedType.LPUTF8Str)] string name, double value);
    [DllImport(Native, CallingConvention = CallingConvention.Cdecl)]
    public static extern void pb_stage([MarshalAs(UnmanagedType.LPUTF8Str)] string name);
    [DllImport(Native, CallingConvention = CallingConvention.Cdecl)]
    public static extern void pb_log([MarshalAs(UnmanagedType.LPUTF8Str)] string line);
    [DllImport(Native, CallingConvention = CallingConvention.Cdecl)]
    private static extern void pb_failure([MarshalAs(UnmanagedType.LPUTF8Str)] string error,
                                          [MarshalAs(UnmanagedType.LPUTF8Str)] string stack);

    // Return a failure code to the native host so it can unwind back to the launcher.
    public static int RunTest(Func<int> main)
    {
        try { return main(); }
        catch (Exception ex)
        {
            pb_failure(ex.GetType().FullName + ": " + ex.Message, ex.ToString());
            return 1;
        }
    }
}
#endif
