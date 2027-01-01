"""Standalone v0.2 game-session simulation. No network, device or hardware access.

The v0.1 server protocol is intentionally unchanged. This preview demonstrates
own-app state changes and opt-in avatar height profiles, not PICO system control.
"""
from dataclasses import dataclass, asdict
import argparse
import copy
import json

MIN_HEIGHT_CM, MAX_HEIGHT_CM = 80, 220  # Prototype UX validation, not hardware standards.
ACTIONS = {"start", "pause", "warn", "resume", "return_to_lobby", "calibrate_height"}


@dataclass
class Player:
    id: str
    scene: str = "lobby"
    last_warning: str = ""
    avatar_height_cm: int | None = None
    pending_height_cm: int | None = None
    opted_in: bool = True

    def apply(self, action, payload):
        if not self.opted_in:
            raise ValueError(f"{self.id}: player opted out")
        if action == "start":
            if self.scene != "lobby":
                raise ValueError("Start requires lobby")
            self.scene = "game"
        elif action == "pause":
            if self.scene != "game":
                raise ValueError("Pause requires active game")
            self.scene = "paused"
        elif action == "warn":
            message = payload.get("message")
            if not isinstance(message, str) or not 1 <= len(message.strip()) <= 160 or any(ord(c) < 32 for c in message):
                raise ValueError("Warning requires 1–160 printable characters")
            self.last_warning = message.strip()
        elif action == "resume":
            if self.scene != "paused":
                raise ValueError("Resume requires paused game")
            self.scene = "game"
        elif action == "return_to_lobby":
            self.scene = "lobby"
            self.pending_height_cm = None
        elif action == "calibrate_height":
            if self.scene == "game":
                raise ValueError("Height profile confirmation requires lobby or pause")
            height = payload.get("height_cm")
            if type(height) is not int or not MIN_HEIGHT_CM <= height <= MAX_HEIGHT_CM:
                raise ValueError(f"Height must be {MIN_HEIGHT_CM}–{MAX_HEIGHT_CM} cm")
            # Operator requests a virtual avatar/UI profile. It is not applied until
            # this individual player explicitly accepts on their own client.
            self.pending_height_cm = height
        else:
            raise ValueError("Unknown own-app action")

    def confirm_height_locally(self, accepted):
        if type(accepted) is not bool:
            raise ValueError("Local response must be boolean")
        if not self.opted_in or self.pending_height_cm is None:
            raise ValueError("No current calibration request")
        if self.scene == "game":
            raise ValueError("Confirm only in lobby or while paused")
        if accepted:
            self.avatar_height_cm = self.pending_height_cm
        self.pending_height_cm = None

    def stop_locally(self):
        self.scene = "lobby"
        self.pending_height_cm = None
        self.opted_in = False


class Simulation:
    def __init__(self, names):
        if not names or len(set(names)) != len(names):
            raise ValueError("Player IDs must be unique")
        self.players = {name: Player(name) for name in names}

    def command(self, action, ids, payload=None):
        if action not in ACTIONS:
            raise ValueError("Unknown own-app action")
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
            raise ValueError("Select unique player IDs")
        if payload is None: payload = {}
        if not isinstance(payload, dict):
            raise ValueError("Expected object payload")
        # No partial group changes when one selected client cannot accept the command.
        staged = {}
        for player_id in ids:
            if player_id not in self.players:
                raise ValueError("Unknown player")
            draft = copy.deepcopy(self.players[player_id])
            draft.apply(action, payload)
            staged[player_id] = draft
        self.players.update(staged)

    def state(self):
        return [asdict(player) for player in self.players.values()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--players", nargs="+", default=["PICO-01", "PICO-02"])
    args = parser.parse_args()
    sim = Simulation(args.players)
    print(json.dumps({"simulated":True,"state":sim.state()}, ensure_ascii=False))
    # Read JSON actions from terminal/stdin. Local responses are intentionally a
    # separate API to model explicit player interaction, not operator authority.
    try:
        while True:
            try: line = input()
            except EOFError: break
            try:
                request = json.loads(line)
                if request.get("local") == "confirm_height":
                    sim.players[request["player"]].confirm_height_locally(request["accept"])
                elif request.get("local") == "stop":
                    sim.players[request["player"]].stop_locally()
                else:
                    sim.command(request["action"], request["devices"], request.get("payload"))
                print(json.dumps({"ok":True,"state":sim.state()}, ensure_ascii=False),flush=True)
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                print(json.dumps({"ok":False,"error":str(exc),"state":sim.state()},ensure_ascii=False),flush=True)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
