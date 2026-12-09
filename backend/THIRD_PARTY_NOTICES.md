# Third party notices

Infliction uses Aider's upstream `RepoMap` implementation from commit `5dc9490bb35f9729ef2c95d00a19ccd30c26339c` in Aider-AI/aider. Aider is licensed under Apache License 2.0. Source: https://github.com/Aider-AI/aider

Infliction bundles the Superpowers agent skills from `obra/superpowers` v7.0.1. The skills are licensed under the MIT License; the original license is included at `builtin_skills/superpowers/LICENSE`. Source: https://github.com/obra/superpowers

Infliction bundles dnlib 4.5.0 and AsmResolver 6.1.0 .NET assemblies for managed-assembly inspection. Both projects are licensed under MIT; license texts are included in `vendor/dotnet`. Sources: https://github.com/0xd4d/dnlib and https://github.com/Washi1337/AsmResolver

The reverse-analysis extra includes Python.NET 3.0.5 and pythonnet/clr_loader runtime components. Python.NET is licensed under MIT. Source: https://github.com/pythonnet/pythonnet

Infliction bundles the FLOSS 3.2.0 and capa 10.0.0 Windows standalone tools from Mandiant FLARE. Both are licensed under Apache License 2.0; license texts are included in `third_party_licenses`. Sources: https://github.com/mandiant/flare-floss and https://github.com/mandiant/capa

Infliction bundles Pyan3 2.9.0 for approximate static Python call-graph analysis. Pyan3 is licensed under GPL-2.0-or-later; its license is included in `third_party_licenses/PYAN-GPL-2.0.md`. Sources: https://github.com/Technologicat/pyan and https://pypi.org/project/pyan3/

Pyan3's runtime dependencies include Jinja2 3.1.6 and MarkupSafe 3.0.3. Their BSD 3-Clause license texts are included in `third_party_licenses`.

Infliction uses Lizard 1.26.1 for static function-level complexity metrics across its supported source languages. Lizard is licensed under MIT; the license is included in `third_party_licenses/LIZARD-MIT.txt`. Sources: https://github.com/terryyin/lizard and https://pypi.org/project/lizard/

Infliction bundles Lupa 2.8 for its isolated Lua bridge. Lupa and its bundled Lua runtime are distributed under their MIT-style licenses; the license text is included in `third_party_licenses/LUPA-MIT.txt`. Sources: https://github.com/scoder/lupa and https://pypi.org/project/lupa/

Infliction bundles debugpy 1.8.22 as its Python Debug Adapter Protocol runtime. It is licensed under MIT; the license text is included in `third_party_licenses/DEBUGPY-MIT.txt`. Source: https://github.com/microsoft/debugpy
