{
  description = "A fullscreen TUI control center for tiling window managers (sway, i3)";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      forAllSystems = f: nixpkgs.lib.genAttrs [ "x86_64-linux" "aarch64-linux" ]
        (system: f nixpkgs.legacyPackages.${system});
      requirements = ps: with ps; [ i3ipc jeepney pyudev tomli-w wcwidth ];
      inherit ((fromTOML (builtins.readFile ./pyproject.toml)).project) version;
    in
    {
      packages = forAllSystems (pkgs:
        let python = pkgs.python3.withPackages requirements;
        in {
          default = pkgs.stdenvNoCC.mkDerivation {
            pname = "tuicc";
            inherit version;
            src = self;

            # `tuicc setup` copies the toggle script to the home folder. A
            # store path in its first line would stop working after an update.
            dontPatchShebangs = true;

            installPhase = ''
              runHook preInstall
              share=$out/share/tuicc
              mkdir -p $share $out/bin
              cp -r main.py src contrib $share/
              substituteInPlace $share/contrib/tuicc \
                --replace-fail 'PYTHON=python3' 'PYTHON=${python}/bin/python3'
              patchShebangs $share/contrib/tuicc $share/contrib/setup.sh
              ${python}/bin/python3 -m compileall -q $share/src
              ln -s $share/contrib/tuicc $out/bin/tuicc
              runHook postInstall
            '';

            meta = {
              description = "A fullscreen TUI control center for tiling window managers (sway, i3)";
              homepage = "https://github.com/Lshika-linux/tuicc";
              license = pkgs.lib.licenses.gpl3Plus;
              platforms = pkgs.lib.platforms.linux;
              mainProgram = "tuicc";
            };
          };
        });

      checks = forAllSystems (pkgs: {
        tests = pkgs.runCommand "tuicc-tests"
          {
            nativeBuildInputs = [
              (pkgs.python3.withPackages (ps: requirements ps ++ [ ps.pytest ]))
              pkgs.git
              pkgs.procps
            ];
          } ''
          cp -r ${self} source && chmod -R u+w source && cd source
          patchShebangs contrib
          export HOME=$TMPDIR
          pytest tests/ -q -p no:cacheprovider
          touch $out
        '';
      });
    };
}
