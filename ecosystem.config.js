module.exports = {
  apps: [
    {
      name: "usb-printer",
      script: "wsgi.py",
      interpreter: "python",
      cwd: __dirname,
      instances: 1,
      autorestart: true,
      watch: false,
      max_memory_restart: "200M",
      env: {
        PYTHONUNBUFFERED: "1",
      },
    },
  ],
};
