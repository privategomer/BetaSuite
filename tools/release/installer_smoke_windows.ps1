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
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowText(
        IntPtr window, StringBuilder text, int capacity);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(
        IntPtr window, StringBuilder text, int capacity);
    [DllImport("user32.dll")] private static extern IntPtr SendMessage(
        IntPtr window, uint message, IntPtr wParam, IntPtr lParam);
    [DllImport("user32.dll")] private static extern bool PostMessage(
        IntPtr window, uint message, IntPtr wParam, IntPtr lParam);

    public static bool ActivateNative(uint pid, string label, bool checkbox) {
        var button = IntPtr.Zero;
        EnumWindows((outer, unused) => {
            uint owner;
            GetWindowThreadProcessId(outer, out owner);
            if (owner != pid) return true;
            EnumChildWindows(outer, (child, ignored) => {
                if (!IsWindowEnabled(child) || !IsWindowVisible(child)) return true;
                GetWindowThreadProcessId(child, out owner);
                if (owner != pid) return true;
                var text = new StringBuilder(1024);
                GetClassName(child, text, text.Capacity);
                if (text.ToString() != "Button") return true;
                GetWindowText(child, text, text.Capacity);
                var caption = text.ToString().Replace("&", "");
                if (!(checkbox ? caption.StartsWith(label, StringComparison.Ordinal) : caption == label)) return true;
                button = child;
                return false;
            }, IntPtr.Zero);
            return button == IntPtr.Zero;
        }, IntPtr.Zero);
        if (button == IntPtr.Zero) return false;
        const uint getCheck = 0xf0, setCheck = 0xf1, click = 0xf5;
        if (!checkbox) return PostMessage(button, click, IntPtr.Zero, IntPtr.Zero);
        if (SendMessage(button, getCheck, IntPtr.Zero, IntPtr.Zero) != IntPtr.Zero) {
            throw new InvalidOperationException("The uninstall app data checkbox was checked by default");
        }
        var checkedState = new IntPtr(1);
        SendMessage(button, setCheck, checkedState, IntPtr.Zero);
        return SendMessage(button, getCheck, IntPtr.Zero, IntPtr.Zero) == checkedState;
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
        if ([SmokeInput]::ActivateNative($AppPid, $Label, [bool]$CheckBox)) { exit 0 }
        Start-Sleep -Milliseconds 250
    }
    throw "Could not activate NSIS control '$Label' in app process $AppPid"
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
