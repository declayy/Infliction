# Anatomical topology assets

The four editable MXA files are from [MHX2](https://github.com/makehumancommunity/mhx2-makehuman-exchange/tree/d31fa95ddf9c9e4c7e7c3f21a865c94dfec92131/import_runtime_mhx2/data/hm8/genitalia). Their individual author and AGPL-3.0 notices are retained in each file. The license text is included in `AGPL-3.0.txt`.

The pack decoder comes from [Ara 3D Gen](https://github.com/TuriaArt/3d-gen-TU/tree/3d78dcad462feeeb64db7fe667a7c34105a10a45/src/core). Its source and MIT notice are included here. The bundled fflate and Three.js components have separate notices in this directory.

The adapter matches MakeHuman UV corners to the generated Ara skin, fits the proxy, transfers bone weights and replaces the corresponding skin triangles. Shape adjustments preserve the attachment boundary. The generator combines a complete body with the requested clothing and exports a rigged GLB. The saved GLB contains the anatomical mesh.

The first use requires access to the Ara base pack on jsDelivr. The current adapter expects an adult Ara character in medium detail and A-pose. Imported third-party models are unaffected.

Run `npm run test:anatomy` from the frontend directory on Windows to exercise all four variants, skin deformation and GLB round trips in Electron. The test requires network access to the Ara data CDN.

To rebuild `ara-pack.js`, install esbuild 0.28.2 and fflate 0.8.4 in a temporary directory, set NODE_PATH to that directory's node_modules and bundle `source/entry.ts` with esbuild using ESM output and the browser platform.
