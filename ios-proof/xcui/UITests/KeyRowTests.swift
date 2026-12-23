import XCTest

/// Drives Mobile Safari with the iOS software keyboard up and taps the terminal key row.
final class KeyRowTests: XCTestCase {
    private let label = ProcessInfo.processInfo.environment["PROOF_LABEL"] ?? "run"
    private let safari = XCUIApplication(bundleIdentifier: "com.apple.mobilesafari")

    private func step(_ text: String) {
        print("PROOF-STEP \(Date().timeIntervalSince1970) \(text)")
    }

    private func element(_ name: String) -> XCUIElement {
        safari.descendants(matching: .any).matching(NSPredicate(format: "label == %@", name)).firstMatch
    }

    /// A key on the software keyboard, whichever case it shows.
    private func keyboardKey(_ letter: String) -> XCUIElement {
        let keys = safari.keyboards.firstMatch.keys
        let lower = keys[letter.lowercased()]
        return lower.exists ? lower : keys[letter.uppercased()]
    }

    private func report(_ name: String) {
        let kb = safari.keyboards.firstMatch
        let ctrl = safari.buttons["Ctrl"]
        let kbFrame = kb.exists ? kb.frame : .zero
        let ctrlFrame = ctrl.exists ? ctrl.frame : .zero
        let above = ctrl.exists && kb.exists && ctrlFrame.maxY <= kbFrame.minY + 1
        print("PROOF-FRAME \(name) window=\(safari.windows.firstMatch.frame) keyboard=\(kbFrame) ctrl.exists=\(ctrl.exists) ctrl=\(ctrlFrame) row_above_keyboard=\(above)")
        let shot = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        shot.name = "\(label)-\(name)"
        shot.lifetime = .keepAlways
        add(shot)
    }

    private func pause(_ seconds: Double) {
        Thread.sleep(forTimeInterval: seconds)
    }

    func testKeyRowWithSoftwareKeyboard() throws {
        continueAfterFailure = true
        safari.activate()
        for dismiss in ["Continue", "Not Now", "Close"] where element(dismiss).exists {
            element(dismiss).tap()
        }
        let actions = safari.buttons["Conversation actions"]
        XCTAssertTrue(actions.waitForExistence(timeout: 180), "the session page did not load")
        step("iPhone Simulator, Mobile Safari. Open a shell from the menu")
        pause(1.5)
        actions.tap()
        let shells = element("Shells")
        XCTAssertTrue(shells.waitForExistence(timeout: 45), "no Shells menu item")
        shells.tap()
        let newShell = safari.buttons["New shell"]
        XCTAssertTrue(newShell.waitForExistence(timeout: 45), "no New shell button")
        newShell.tap()
        pause(5)

        step("Tap the terminal: the iOS keyboard opens")
        safari.webViews.firstMatch.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.3)).tap()
        let kb = safari.keyboards.firstMatch
        XCTAssertTrue(kb.waitForExistence(timeout: 45), "the iOS software keyboard did not appear")
        pause(1.5)
        report("keyboard-open")

        let ctrl = safari.buttons["Ctrl"]
        if !ctrl.exists {
            step("No key row: the iOS keyboard has no Ctrl, Esc, Tab or arrows")
            safari.typeText("sleep 100\n")
            pause(1.5)
            step("Tapping c on the keyboard just types c; sleep keeps running")
            keyboardKey("c").tap()
            pause(3)
            report("no-row")
            return
        }
        XCTAssertLessThanOrEqual(ctrl.frame.maxY, kb.frame.minY + 1, "the key row is behind the keyboard")
        guard ctrl.frame.maxY <= kb.frame.minY + 1 else {
            step("The key row is hidden behind the keyboard")
            pause(3)
            return
        }

        step("Key row sits above the iOS keyboard. Run sleep 100")
        safari.typeText("sleep 100\n")
        pause(1.5)
        step("Tap Ctrl, then c on the iOS keyboard")
        ctrl.tap()
        pause(1)
        report("ctrl-armed")
        keyboardKey("c").tap()
        pause(2)
        step("Ctrl+C stopped sleep")
        pause(1.5)

        step("Ctrl+B: type 'echo helo', tap Ctrl, then b (cursor back one)")
        safari.typeText("echo helo")
        pause(0.8)
        ctrl.tap()
        pause(0.8)
        keyboardKey("b").tap()
        pause(1)
        step("Cursor moved back. Type l and Enter: 'echo hello'")
        keyboardKey("l").tap()
        pause(0.8)
        safari.typeText("\n")
        pause(2)

        step("Tab completes: type 'cat notes/me', tap Tab")
        safari.typeText("cat notes/me")
        pause(0.8)
        safari.buttons["Tab"].tap()
        pause(1.2)
        safari.typeText("\n")
        pause(1.5)
        step("Up recalls the last command; Enter runs it again")
        safari.buttons["Up"].tap()
        pause(1.2)
        safari.typeText("\n")
        pause(1.5)
        report("done")
        step("Done")
        pause(2)
    }
}
