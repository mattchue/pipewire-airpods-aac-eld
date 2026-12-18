{
  description = "Apple AAC-ELD Bluetooth codec for PipeWire, with AirPods Game Mode latency";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs =
    { self, nixpkgs }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      forAll = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in
    {
      lib.patchPipewire =
        pipewire:
        pipewire.overrideAttrs (old: {
          patches = (old.patches or [ ]) ++ [ ./pipewire-airpods-aac-eld.patch ];
        });

      packages = forAll (pkgs: {
        pipewire = self.lib.patchPipewire pkgs.pipewire;
        airpods-game-mode = pkgs.writers.writePython3Bin "airpods-game-mode" {
          flakeIgnore = [ "E501" ];
        } (builtins.readFile ./airpods-game-mode.py);
      });

      nixosModules.default = import ./module.nix self;
    };
}
