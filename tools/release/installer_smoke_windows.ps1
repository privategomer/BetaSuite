param(
    [int]$AppPid,
    [string]$Label,
    [int]$Seconds,
    [switch]$Radio,
    [switch]$CheckBox
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, WindowsBase
Add-Type @'
using System;
using System.Runtime.InteropServices;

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
$root = [System.Windows.Automation.AutomationElement]::RootElement
$pidProperty = [System.Windows.Automation.AutomationElement]::ProcessIdProperty
$controlProperty = [System.Windows.Automation.AutomationElement]::ControlTypeProperty
$windowCondition = [System.Windows.Automation.PropertyCondition]::new($pidProperty, $AppPid)
$controlType = if ($Radio) { [System.Windows.Automation.ControlType]::RadioButton } else {
    if ($CheckBox) { [System.Windows.Automation.ControlType]::CheckBox } else {
        [System.Windows.Automation.ControlType]::Button
    }
}
$condition = [System.Windows.Automation.PropertyCondition]::new($controlProperty, $controlType)
$clock = [System.Diagnostics.Stopwatch]::StartNew()
while ($clock.Elapsed.TotalSeconds -lt $Seconds -and (Get-Process -Id $AppPid -ErrorAction SilentlyContinue)) {
    foreach ($window in $root.FindAll([System.Windows.Automation.TreeScope]::Children, $windowCondition)) {
        try {
            foreach ($control in $window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)) {
                $current = $control.Current
                if (-not $current.IsEnabled -or $current.IsOffscreen) { continue }
                $matchesLabel = if ($Radio -or $CheckBox) {
                    $current.Name.StartsWith($Label, [StringComparison]::Ordinal)
                } else { $current.Name -ceq $Label }
                if (-not $matchesLabel) { continue }
                $pattern = $null
                if ($CheckBox) {
                    if (-not $control.TryGetCurrentPattern(
                        [System.Windows.Automation.TogglePattern]::Pattern, [ref]$pattern)) { continue }
                    if ($pattern.Current.ToggleState -ne [System.Windows.Automation.ToggleState]::Off) {
                        throw 'The uninstall app data checkbox was checked by default'
                    }
                    $pattern.Toggle()
                    exit 0
                }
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
