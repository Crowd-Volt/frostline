import platform.UIKit.UIDevice

actual fun system(): String = UIDevice.currentDevice.run { "$systemName $systemVersion" }
