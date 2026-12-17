# free signals: https://194-242-56-10.sslip.io/m/gh
"""测试不读取本机在网页填写的来源密钥：否则用假密钥的用例会拿到真密钥。"""
import os
import tempfile

os.environ['FINANCE_LAB_SOURCE_KEYS_PATH'] = os.path.join(tempfile.mkdtemp(prefix='finance-lab-keys-'), 'source_keys.json')
