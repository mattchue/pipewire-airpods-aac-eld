self:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.airpods-aac-eld;
  pipewire = self.lib.patchPipewire cfg.basePackage;
  gameMode = self.packages.${pkgs.stdenv.hostPlatform.system}.airpods-game-mode;
in
{
  options.services.airpods-aac-eld = {
    enable = lib.mkEnableOption "PipeWire with the Apple AAC-ELD Bluetooth codec";

    basePackage = lib.mkOption {
      type = lib.types.package;
      default = pkgs.pipewire;
      defaultText = lib.literalExpression "pkgs.pipewire";
      description = ''
        PipeWire to add the codec patch to. Set this to your own patched
        PipeWire to keep its other patches; services.pipewire.package is
        set to this plus the codec.
      '';
    };

    gameMode = {
      addresses = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
        example = [ "AA:BB:CC:DD:EE:FF" ];
        description = ''
          Bluetooth addresses of AirPods to put into Game Mode (a ~30 ms
          playback buffer) whenever they connect.
        '';
      };
      onDemand = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
        example = [ "AA:BB:CC:DD:EE:FF" ];
        description = ''
          Addresses of AirPods that stay at their normal buffer until
          `airpods-game-mode set ADDRESS on`.
        '';
      };
      command = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        example = "pods set audio_latency {ms}";
        description = ''
          Command that sends a latency request through an app that already
          holds the AirPods' control session, instead of opening a second one.
        '';
      };
      latency = lib.mkOption {
        type = lib.types.enum [ 30 60 ];
        default = 30;
        description = "Buffer target in milliseconds. iPhone Game Mode uses 30.";
      };
    };
  };

  config = lib.mkIf cfg.enable {
    services.pipewire.package = pipewire;
    services.pipewire.wireplumber.package = pkgs.wireplumber.override { inherit pipewire; };

    environment.systemPackages = [ gameMode ];

    systemd.user.services.airpods-game-mode = lib.mkIf (cfg.gameMode.addresses ++ cfg.gameMode.onDemand != [ ]) {
      description = "Low-latency (Game Mode) buffer for AirPods";
      wantedBy = [ "default.target" ];
      path = [
        pkgs.systemd
        pkgs.pulseaudio
      ];
      serviceConfig = {
        ExecStart = lib.escapeShellArgs (
          [
            "${gameMode}/bin/airpods-game-mode"
            "--latency"
            (toString cfg.gameMode.latency)
          ]
          ++ lib.optionals (cfg.gameMode.command != null) [
            "--command"
            cfg.gameMode.command
          ]
          ++ lib.concatMap (a: [
            "--on-demand"
            a
          ]) cfg.gameMode.onDemand
          ++ cfg.gameMode.addresses
        );
        Restart = "always";
        RestartSec = 5;
      };
    };
  };
}
