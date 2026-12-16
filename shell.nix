let
  nixpkgs = builtins.fetchTarball "https://github.com/cjshearer/nixpkgs/archive/8f464cdedc58cbb88c6d38bc4ab021132c5f3b81.tar.gz";
  pkgs = import nixpkgs {};
in
pkgs.mkShell {
  packages = [
    pkgs.nodejs_24
    pkgs.pnpm
  ];
}
