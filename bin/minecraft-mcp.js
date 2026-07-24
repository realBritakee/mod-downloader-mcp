#!/usr/bin/env node

const { spawn } = require('child_process');
const path = require('path');

// Resolve the root directory of the package
const projectRoot = path.resolve(__dirname, '..');

// Helper to spawn Python process
function launchPython(pythonCmd) {
  const child = spawn(pythonCmd, ['-m', 'minecraft_mcp.server'], {
    cwd: projectRoot,
    stdio: 'inherit',
    env: process.env
  });

  child.on('error', (err) => {
    if (pythonCmd === 'python') {
      // Retry with python3 if 'python' is not found
      launchPython('python3');
    } else {
      console.error('Failed to launch Python server process:', err);
      process.exit(1);
    }
  });

  child.on('exit', (code) => {
    process.exit(code || 0);
  });
}

launchPython('python');
