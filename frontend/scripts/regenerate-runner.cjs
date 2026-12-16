const {spawn}=require('node:child_process');
require('./regenerate-smoke.cjs');
const child=spawn(require('node:path').resolve(__dirname,'../node_modules/electron/dist/electron.exe'),[require('node:path').join(__dirname,'anatomy-electron.cjs')],{stdio:'inherit'});
child.on('exit',code=>process.exit(code??1));
