param([int]$AppPid, [string]$Label)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, WindowsBase
$root = [System.Windows.Automation.AutomationElement]::RootElement
$owner = [System.Windows.Automation.PropertyCondition]::new(
    [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $AppPid)
$named = [System.Windows.Automation.PropertyCondition]::new(
    [System.Windows.Automation.AutomationElement]::NameProperty, $Label)
$clock = [System.Diagnostics.Stopwatch]::StartNew()
while ($clock.Elapsed.TotalSeconds -lt 20 -and (Get-Process -Id $AppPid -ErrorAction SilentlyContinue)) {
    foreach ($window in $root.FindAll([System.Windows.Automation.TreeScope]::Children, $owner)) {
        try {
            foreach ($node in $window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $named)) {
                if (-not $node.Current.IsOffscreen) { exit 0 }
            }
        } catch [System.Windows.Automation.ElementNotAvailableException] {
            # WebView2 can replace the status node during a restart.
        }
    }
    Start-Sleep -Milliseconds 150
}
throw "Missing visible text '$Label' in app process $AppPid"
