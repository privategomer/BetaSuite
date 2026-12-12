param([int]$AppPid, [string]$Ready, [string]$Exited, [string]$RestartLabel)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, WindowsBase
$app = [System.Diagnostics.Process]::GetProcessById($AppPid)
$scope = [System.Windows.Automation.TreeScope]::Descendants
$element = [System.Windows.Automation.AutomationElement]

function Wait-Status([string]$Label, [switch]$Restart) {
    Write-Output "Checking '$Label' in app process $AppPid"
    $status = [System.Windows.Automation.PropertyCondition]::new($element::NameProperty, $Label)
    if ($Restart) {
        $detail = [System.Windows.Automation.AndCondition]::new(
            [System.Windows.Automation.PropertyCondition]::new($element::NameProperty, $RestartLabel),
            [System.Windows.Automation.PropertyCondition]::new(
                $element::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button))
    } else {
        # The driver supplies each exact version only after the page observes that PID.
        $version = [Console]::ReadLine()
        if (-not $version) { throw 'No engine version from the desktop driver' }
        $detail = [System.Windows.Automation.PropertyCondition]::new($element::NameProperty, $version)
    }
    $clock = [System.Diagnostics.Stopwatch]::StartNew()
    while ($clock.Elapsed.TotalSeconds -lt 20 -and -not $app.HasExited) {
        Start-Sleep -Milliseconds 150
        $app.Refresh()
        if ($app.MainWindowHandle -eq [IntPtr]::Zero) { continue }
        try {
            $window = $element::FromHandle($app.MainWindowHandle)
            $node = $window.FindFirst($scope, $status)
            if (-not $node -or $node.Current.IsOffscreen) { continue }
            $control = $window.FindFirst($scope, $detail)
            if (-not $control -or $control.Current.IsOffscreen) { continue }
            if ($Restart) {
                if (-not $control.Current.IsEnabled) { continue }
                $control.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
            }
            return
        } catch [System.Windows.Automation.ElementNotAvailableException] {
            # WebView2 can replace the status node during a restart.
        }
    }
    throw "Timed out checking '$Label' in app process $AppPid"
}

Wait-Status $Ready
New-Item -ItemType File -Path 'ready-visible' | Out-Null
Wait-Status $Exited -Restart
Wait-Status $Ready
Set-Content -Path 'window-handle' -Value ($app.MainWindowHandle.ToInt64()) -Encoding Ascii
