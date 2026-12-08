param(
    [int]$AppPid,
    [string]$Label,
    [int]$Seconds,
    [switch]$Radio,
    [switch]$CheckBox,
    [switch]$Native
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, WindowsBase
Add-Type @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public static class SmokeInput {
    [StructLayout(LayoutKind.Sequential)]
    private struct Point {
        public int X;
        public int Y;
    }

    [DllImport("user32.dll")] private static extern IntPtr WindowFromPhysicalPoint(Point point);
    [DllImport("user32.dll")] private static extern IntPtr GetAncestor(IntPtr window, uint flags);
    [DllImport("user32.dll")] private static extern bool SetPhysicalCursorPos(int x, int y);
    [DllImport("user32.dll")] private static extern void mouse_event(
        uint flags, uint x, uint y, uint data, UIntPtr extra);
    private delegate bool WindowCallback(IntPtr window, IntPtr unused);
    [DllImport("user32.dll")] private static extern bool EnumWindows(WindowCallback callback, IntPtr unused);
    [DllImport("user32.dll")] private static extern bool EnumChildWindows(IntPtr parent, WindowCallback callback, IntPtr unused);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
    [DllImport("user32.dll")] private static extern bool IsWindowEnabled(IntPtr window);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(
        IntPtr window, StringBuilder text, int capacity);
    [DllImport("user32.dll", ExactSpelling = true)] private static extern IntPtr SendMessageTimeoutW(
        IntPtr window, uint message, IntPtr wParam, IntPtr lParam, uint flags, uint timeout, out UIntPtr result);
    [DllImport("user32.dll", EntryPoint = "SendMessageTimeoutW", ExactSpelling = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr ReadMessageTimeout(
        IntPtr window, uint message, IntPtr wParam, [Out] StringBuilder lParam,
        uint flags, uint timeout, out UIntPtr result);
    [DllImport("user32.dll")] private static extern bool PostMessage(
        IntPtr window, uint message, IntPtr wParam, IntPtr lParam);

    private const uint abortIfHung = 0x2, timeoutMs = 250;

    private static bool BelongsTo(IntPtr window, uint pid) {
        uint owner;
        GetWindowThreadProcessId(window, out owner);
        return owner == pid;
    }

    private static string WindowClass(IntPtr window) {
        var name = new StringBuilder(80);
        GetClassName(window, name, name.Capacity);
        return name.ToString();
    }

    private static string Caption(IntPtr window) {
        // GetWindowText does not retrieve another process's child-control text.
        const uint getText = 0x000d;
        var text = new StringBuilder(160);
        UIntPtr ignored;
        return ReadMessageTimeout(window, getText, new IntPtr(text.Capacity), text,
            abortIfHung, timeoutMs, out ignored) == IntPtr.Zero ? "<unavailable>" : text.ToString();
    }

    private static UIntPtr ButtonMessage(IntPtr button, uint message, string operation) {
        UIntPtr result;
        if (SendMessageTimeoutW(button, message, IntPtr.Zero, IntPtr.Zero,
            abortIfHung, timeoutMs, out result) == IntPtr.Zero) {
            throw new TimeoutException("NSIS button did not respond to " + operation);
        }
        return result;
    }

    public static bool ActivateNative(uint pid, string label, bool checkbox) {
        var button = IntPtr.Zero;
        string failure = null;
        var examined = 0;
        EnumWindows((outer, unused) => {
            if (!BelongsTo(outer, pid)) return true;
            EnumChildWindows(outer, (child, ignored) => {
                if (!IsWindowEnabled(child) || !IsWindowVisible(child)) return true;
                if (!BelongsTo(child, pid)) return true;
                var windowClass = WindowClass(child);
                var status = label == "Close" && windowClass == "Static";
                if (!status && windowClass != "Button") return true;
                if (++examined > 16) return false;
                var caption = Caption(child).Replace("&", "");
                if (status) {
                    if (!caption.StartsWith("App data removal did not complete", StringComparison.Ordinal)) return true;
                    failure = caption;
                    return false;
                }
                if (!(checkbox ? caption.StartsWith(label, StringComparison.Ordinal) : caption == label)) return true;
                button = child;
                return false;
            }, IntPtr.Zero);
            return button == IntPtr.Zero && failure == null && examined < 16;
        }, IntPtr.Zero);
        if (failure != null) throw new InvalidOperationException(failure);
        if (button == IntPtr.Zero || !BelongsTo(button, pid)) return false;
        const uint getCheck = 0xf0, click = 0xf5;
        if (!checkbox) return PostMessage(button, click, IntPtr.Zero, IntPtr.Zero);
        if (ButtonMessage(button, getCheck, "reading its initial state") != UIntPtr.Zero) {
            throw new InvalidOperationException("The uninstall app data checkbox was checked by default");
        }
        ButtonMessage(button, click, "clicking the checkbox");
        if (ButtonMessage(button, getCheck, "reading its selected state") != new UIntPtr(1)) {
            throw new InvalidOperationException("The uninstall app data checkbox stayed unchecked after clicking");
        }
        return true;
    }

    public static string DescribeNative(uint pid) {
        var windows = new List<string>();
        var controls = new List<string>();
        EnumWindows((outer, unused) => {
            if (!BelongsTo(outer, pid)) return true;
            windows.Add(WindowClass(outer) + " [" + DisplayCaption(outer) + "]");
            if (controls.Count < 12) {
                EnumChildWindows(outer, (child, ignored) => {
                    if (BelongsTo(child, pid)) {
                        controls.Add(WindowClass(child) + " [" + DisplayCaption(child) + "]" +
                            (IsWindowVisible(child) ? "" : " (hidden)") + (IsWindowEnabled(child) ? "" : " (disabled)"));
                    }
                    return controls.Count < 12;
                }, IntPtr.Zero);
            }
            return windows.Count < 4;
        }, IntPtr.Zero);
        return "PID " + pid + ". Windows: " + (windows.Count == 0 ? "<none>" : String.Join(" | ", windows)) +
            ". Controls: " + (controls.Count == 0 ? "<none>" : String.Join(" | ", controls));
    }

    private static string DisplayCaption(IntPtr window) {
        return Caption(window).Replace("\r", " ").Replace("\n", " ");
    }

    public static bool Click(int x, int y, IntPtr expectedWindow) {
        var point = new Point { X = x, Y = y };
        const uint rootWindow = 2;
        const uint leftDown = 2;
        const uint leftUp = 4;
        if (expectedWindow == IntPtr.Zero ||
            GetAncestor(WindowFromPhysicalPoint(point), rootWindow) != expectedWindow ||
            !SetPhysicalCursorPos(x, y)) {
            return false;
        }
        mouse_event(leftDown, 0, 0, 0, UIntPtr.Zero);
        mouse_event(leftUp, 0, 0, 0, UIntPtr.Zero);
        return true;
    }
}
'@
$clock = [System.Diagnostics.Stopwatch]::StartNew()
if ($Native) {
    # Standard NSIS controls can be present without a UIA Toggle provider.
    while ($clock.Elapsed.TotalSeconds -lt $Seconds -and (Get-Process -Id $AppPid -ErrorAction SilentlyContinue)) {
        try {
            if ([SmokeInput]::ActivateNative($AppPid, $Label, $CheckBox.IsPresent)) { exit 0 }
        } catch {
            throw "$($_.Exception.Message) $([SmokeInput]::DescribeNative($AppPid))"
        }
        Start-Sleep -Milliseconds 250
    }
    throw "Could not activate NSIS control '$Label'. $([SmokeInput]::DescribeNative($AppPid))"
}
$root = [System.Windows.Automation.AutomationElement]::RootElement
$pidProperty = [System.Windows.Automation.AutomationElement]::ProcessIdProperty
$controlProperty = [System.Windows.Automation.AutomationElement]::ControlTypeProperty
$windowCondition = [System.Windows.Automation.PropertyCondition]::new($pidProperty, $AppPid)
$controlType = if ($Radio) { [System.Windows.Automation.ControlType]::RadioButton } else {
    [System.Windows.Automation.ControlType]::Button
}
$condition = [System.Windows.Automation.PropertyCondition]::new($controlProperty, $controlType)
while ($clock.Elapsed.TotalSeconds -lt $Seconds -and (Get-Process -Id $AppPid -ErrorAction SilentlyContinue)) {
    foreach ($window in $root.FindAll([System.Windows.Automation.TreeScope]::Children, $windowCondition)) {
        try {
            foreach ($control in $window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)) {
                $current = $control.Current
                if (-not $current.IsEnabled -or $current.IsOffscreen) { continue }
                $matchesLabel = if ($Radio) {
                    $current.Name.StartsWith($Label, [StringComparison]::Ordinal)
                } else { $current.Name -ceq $Label }
                if (-not $matchesLabel) { continue }
                $pattern = $null
                if ($Radio -and $control.TryGetCurrentPattern(
                    [System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
                    $pattern.Select()
                    exit 0
                }
                if (-not $Radio -and $control.TryGetCurrentPattern(
                    [System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
                    $pattern.Invoke()
                    exit 0
                }
                # WebView2 can expose an enabled radio without SelectionItem.
                # Click its UIA point only when the installed app still owns it.
                $point = [System.Windows.Point]::new(0.0, 0.0)
                if (-not $control.TryGetClickablePoint([ref]$point)) {
                    $bounds = $current.BoundingRectangle
                    if ($bounds.IsEmpty) { continue }
                    $point = [System.Windows.Point]::new(
                        $bounds.X + $bounds.Width / 2, $bounds.Y + $bounds.Height / 2)
                }
                $windowHandle = [IntPtr]::new($window.Current.NativeWindowHandle)
                if ([SmokeInput]::Click([int]$point.X, [int]$point.Y, $windowHandle)) {
                    exit 0
                }
            }
        } catch [System.Windows.Automation.ElementNotAvailableException] {
            # WebView2 replaces the accessibility nodes as the page changes.
        }
    }
    Start-Sleep -Seconds 1
}
throw "Could not activate setup control '$Label' in app process $AppPid"
