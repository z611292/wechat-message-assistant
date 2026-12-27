// Read-only Windows UI Automation probe. No text is written to stdout.
using System;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Automation;

class EditorProbe
{
    [DllImport("user32.dll")]
    static extern bool SetProcessDpiAwarenessContext(IntPtr context);

    static int Main(string[] args)
    {
        try
        {
            try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch (EntryPointNotFoundException) { }
            if (args.Length != 7) return Unavailable();
            int pid = int.Parse(args[0], CultureInfo.InvariantCulture);
            int x = int.Parse(args[1], CultureInfo.InvariantCulture);
            int y = int.Parse(args[2], CultureInfo.InvariantCulture);
            int left = int.Parse(args[3], CultureInfo.InvariantCulture);
            int top = int.Parse(args[4], CultureInfo.InvariantCulture);
            int right = int.Parse(args[5], CultureInfo.InvariantCulture);
            int bottom = int.Parse(args[6], CultureInfo.InvariantCulture);
            AutomationElement element = AutomationElement.FromPoint(new Point(x, y));
            for (int i = 0; element != null && i < 6; i++)
            {
                var current = element.Current;
                if (current.ProcessId != pid) return Unavailable();
                var r = current.BoundingRectangle;
                bool editor = current.ControlType == ControlType.Edit ||
                              current.ControlType == ControlType.Document;
                bool inRegion = !r.IsEmpty && r.Width >= 50 && r.Height >= 10 &&
                    r.Left >= left - 25 && r.Right <= right + 100 &&
                    r.Top >= top - 250 && r.Bottom <= bottom + 70 &&
                    r.Top <= y && r.Bottom >= y && r.Left <= x && r.Right >= x;
                if (editor && inRegion && !current.IsPassword)
                {
                    object pattern;
                    bool readable = false, hasContent = false;
                    if (element.TryGetCurrentPattern(TextPattern.Pattern, out pattern))
                    {
                        var range = ((TextPattern)pattern).DocumentRange;
                        string value = range.GetText(4096) ?? "";
                        hasContent |= value.TrimEnd('\r', '\n', '\u200b').Length > 0;
                        hasContent |= range.GetChildren().Length > 0;
                        readable = true;
                    }
                    if (element.TryGetCurrentPattern(ValuePattern.Pattern, out pattern))
                    {
                        string value = ((ValuePattern)pattern).Current.Value ?? "";
                        hasContent |= value.TrimEnd('\r', '\n', '\u200b').Length > 0;
                        readable = true;
                    }
                    if (!readable) return Unavailable();
                    Console.Write(hasContent ? "nonempty" : "empty");
                    return 0;
                }
                element = TreeWalker.RawViewWalker.GetParent(element);
            }
        }
        catch (Exception) { }
        return Unavailable();
    }

    static int Unavailable()
    {
        Console.Write("unavailable");
        return 0;
    }
}
