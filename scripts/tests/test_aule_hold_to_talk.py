"""The Aule board's talk button and its screen between turns, on the host.

The button handlers (aule_board.cc InitializeButtons) and the application's state handler
(application.cc HandleStateChangedEvent) are compiled unchanged against stand-ins that
record what they call.
"""

import os
import shlex
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def definition(source, signature):
    start = source.index(signature)
    brace = source.index("{", start)
    depth, end = 1, brace + 1
    while depth:
        depth += (source[end] == "{") - (source[end] == "}")
        end += 1
    return source[start:end]


COMMON = r'''
    #include <cstdio>
    #include <functional>
    #include <string>
    #include <vector>

    enum DeviceState {
        kDeviceStateUnknown, kDeviceStateStarting, kDeviceStateWifiConfiguring,
        kDeviceStateIdle, kDeviceStateConnecting, kDeviceStateListening,
        kDeviceStateSpeaking, kDeviceStateNotifying, kDeviceStateUpgrading,
        kDeviceStateActivating, kDeviceStateAudioTesting, kDeviceStateFatalError,
    };
    enum ListeningMode { kListeningModeAutoStop, kListeningModeManualStop, kListeningModeRealtime };
    std::vector<std::string> calls;
    #define ESP_LOGI(...) ((void)0)
    #define ESP_LOGW(...) ((void)0)
'''


class AuleHoldToTalkTest(unittest.TestCase):
    def compile_and_run(self, source, *defines):
        compiler = shlex.split(os.environ.get("CXX", "c++"))
        if not compiler or shutil.which(compiler[0]) is None:
            self.skipTest("requires a host C++23 compiler")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "driver.cc").write_text(source)
            compiled = subprocess.run(
                compiler + ["-std=c++23", *defines, str(path / "driver.cc"), "-o",
                            str(path / "driver")],
                capture_output=True, text=True,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run([str(path / "driver")], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout

    def press_and_release(self, state):
        buttons = definition((ROOT / "main/boards/aule/aule-v0.2/aule_board.cc").read_text(),
                             "void InitializeButtons()")
        source = COMMON + r'''
            struct Application {
                DeviceState state = kDeviceStateIdle;
                static Application& GetInstance() { static Application app; return app; }
                DeviceState GetDeviceState() const { return state; }
                void StartListening() { calls.push_back("StartListening"); }
                void StopListening() { calls.push_back("StopListening"); }
                void ToggleChatState() { calls.push_back("ToggleChatState"); }
            };
            struct Button {
                std::function<void()> down, up, click;
                void OnPressDown(std::function<void()> f) { down = std::move(f); }
                void OnPressUp(std::function<void()> f) { up = std::move(f); }
                void OnClick(std::function<void()> f) { click = std::move(f); }
            };
            struct Board {
                Button talk_button_;
                void EnterWifiConfigMode() { calls.push_back("EnterWifiConfigMode"); }
        ''' + buttons + r'''
            };
            int main() {
                Board board;
                board.InitializeButtons();
                Application::GetInstance().state = static_cast<DeviceState>(STATE);
                auto& button = board.talk_button_;
                if (button.click) return 3;  // a click must not toggle anything any more
                if (!button.down || !button.up) return 4;
                button.down();
                calls.push_back("|");
                button.up();
                for (auto& call : calls) std::printf("%s ", call.c_str());
            }
        '''
        return self.compile_and_run(source, f"-DSTATE={state}").split()

    def test_press_starts_a_turn_and_release_ends_it(self):
        for state in (3, 6):  # idle, speaking
            with self.subTest(state=state):
                self.assertEqual(self.press_and_release(state),
                                 ["StartListening", "|", "StopListening"])

    def test_press_while_starting_opens_wifi_setup(self):
        self.assertEqual(self.press_and_release(1), ["EnterWifiConfigMode", "|", "StopListening"])

    def test_press_while_waiting_to_be_linked_does_not_cancel_it(self):
        self.assertEqual(self.press_and_release(9), ["|", "StopListening"])

    def idle_screen(self, *defines):
        handler = definition((ROOT / "main/application.cc").read_text(),
                             "void Application::HandleStateChangedEvent()")
        source = COMMON + r'''
            namespace Lang::Strings {
                constexpr const char* STANDBY = "standby";
                constexpr const char* CONNECTING = "connecting";
                constexpr const char* LISTENING = "listening";
                constexpr const char* SPEAKING = "speaking";
            }
            struct Display {
                void SetStatus(const char*) {}
                void SetEmotion(const char*) {}
                void ClearChatMessages() { calls.push_back("ClearChatMessages"); }
                void SetChatMessage(const char* role, const char* text) {
                    calls.push_back(std::string("SetChatMessage:") + role + ":" + text);
                }
            };
            struct Led { void OnStateChanged() {} };
            struct Board {
                Display display; Led led;
                static Board& GetInstance() { static Board board; return board; }
                Display* GetDisplay() { return &display; }
                Led* GetLed() { return &led; }
            };
            struct AudioService {
                void EnableVoiceProcessing(bool) {}
                void EnableWakeWordDetection(bool) {}
                bool IsAudioProcessorRunning() { return true; }
                bool IsPlaybackIdle() { return true; }
                bool IsAfeWakeWord() { return false; }
                void ResetDecoder() {}
            };
            struct StateMachine {
                DeviceState state;
                DeviceState GetState() const { return state; }
            };
            struct Application {
                StateMachine state_machine_{kDeviceStateIdle};
                int clock_ticks_ = 0;
                bool pending_listening_start_ = false;
                bool play_popup_on_listening_ = false;
                ListeningMode listening_mode_ = kListeningModeManualStop;
                std::string last_error_message_;
                AudioService audio_service_;
                void StartListeningAudio() {}
                void ConfigureWakeWordForListening() {}
                void HandleStateChangedEvent();
            };
        ''' + handler + r'''
            int main() {
                Application app;
                // The tutor's sentence is on screen; "tts stop" in manual mode returns to idle.
                app.state_machine_.state = kDeviceStateIdle;
                app.HandleStateChangedEvent();
                for (auto& call : calls) std::printf("%s\n", call.c_str());
            }
        '''
        return self.compile_and_run(source, *defines).splitlines()

    def test_the_last_sentence_stays_when_the_board_keeps_it(self):
        self.assertNotIn("ClearChatMessages", self.idle_screen("-DCONFIG_KEEP_LAST_REPLY_ON_IDLE=1"))

    def test_other_boards_still_clear_the_screen_on_idle(self):
        self.assertIn("ClearChatMessages", self.idle_screen())

    def test_the_aule_board_turns_the_option_on(self):
        kconfig = (ROOT / "main/Kconfig.projbuild").read_text()
        option = kconfig[kconfig.index("config KEEP_LAST_REPLY_ON_IDLE"):]
        option = option[:option.index("\n\n")]
        self.assertIn("default y if BOARD_TYPE_AULE_V0_2", option)


if __name__ == "__main__":
    unittest.main()
