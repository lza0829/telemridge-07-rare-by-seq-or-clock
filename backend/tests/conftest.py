import os

# 必须在 app.main 导入前生效：模块导入即跑种子
os.environ.setdefault("TELEMRIDGE_DB", "/tmp/telemridge_pytest_bootstrap.db")
