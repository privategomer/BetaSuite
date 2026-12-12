param([int]$AppPid, [string]$Label, [string]$VersionLabel, [string]$Button)
$ErrorActionPreference = 'Stop'
Write-Output "Checking '$Label' in app process $AppPid"
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, WindowsBase
$app = [System.Diagnostics.Process]::GetProcessById($AppPid)
$scope = [System.Windows.Automation.TreeScope]::Descendants
$element = [System.Windows.Automation.AutomationElement]
$labels = @($Label)
if ($VersionLabel) { $labels += $VersionLabel }
$conditions = foreach ($text in $labels) {
    [System.Windows.Automation.PropertyCondition]::new($element::NameProperty, $text)
}
if ($Button) {
    $restart = [System.Windows.Automation.AndCondition]::new(
        [System.Windows.Automation.PropertyCondition]::new($element::NameProperty, $Button),
        [System.Windows.Automation.PropertyCondition]::new(
            $element::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button))
}
$clock = [System.Diagnostics.Stopwatch]::StartNew()
while ($clock.Elapsed.TotalSeconds -lt 20 -and -not $app.HasExited) {
    Start-Sleep -Milliseconds 150
    $app.Refresh()
    if ($app.MainWindowHandle -eq [IntPtr]::Zero) { continue }
    try {
        # Restrict provider calls to the desktop window, including its WebView2 children.
        $window = $element::FromHandle($app.MainWindowHandle)
        $found = $true
        foreach ($condition in $conditions) {
            $node = $window.FindFirst($scope, $condition)
            if (-not $node -or $node.Current.IsOffscreen) { $found = $false; break }
        }
        if (-not $found) { continue }
        if ($Button) {
            $control = $window.FindFirst($scope, $restart)
            if (-not $control -or $control.Current.IsOffscreen -or -not $control.Current.IsEnabled) { continue }
            $control.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
        }
        exit 0
    } catch [System.Windows.Automation.ElementNotAvailableException] {
        # WebView2 can replace the status node during a restart.
    }
}
throw "Timed out checking '$Label' '$VersionLabel' '$Button' in app process $AppPid"
