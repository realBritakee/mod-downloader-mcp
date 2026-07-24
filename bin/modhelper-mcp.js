#!/usr/bin/env node

const { spawn } = require('child_process');
const path = require('path');

// Resolve project root directory
const projectRoot = path.resolve(__dirname, '..');

function launchPython() {
  const pythonCmd = process.platform === 'win32' ? 'python' : 'python3';
  
  // Set PYTHONPATH so Python can locate modhelper_mcp package
  const env = { ...process.env, PYTHONPATH: projectRoot };

  const pyProcess = spawn(pythonCmd, ['-m', 'modhelper_mcp.server', ...process.argv.slice(2)], {
    cwd: projectRoot,
    env: env,
    stdio: 'inherit'
  });

  pyProcess.on('error', (err) => {
    console.error(`Failed to launch Python ModHelper-MCP server (${pythonCmd}):`, err.message);
    console.error('Please ensure Python 3.10+ is installed and available on your system PATH.');
    process.exit(1);
  });

  pyProcess.on('exit', (code) => {
    process.exit(code || 0);
  });
}

launchPython();
