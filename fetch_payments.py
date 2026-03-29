import os
import re
import csv
import json
import logging
import argparse
import imaplib
import email
from email.header import decode_header
from datetime import datetime, timedelta

def setup_logging():
    if not os.path.exists('logs'):
        os.makedirs('logs')
    log_filename = f"logs/fetch_payments_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(levelname)s - %(message)s',
        handlers=[
            logging.FileHandler(log_filename, encoding='utf-8'),
            logging.StreamHandler()
        ]
    )
    return logging.getLogger(__name__)

def decode_str(s):
    if not s:
        return ""
    try:
        decoded_parts = decode_header(s)
        result = ""
        for value, charset in decoded_parts:
            if isinstance(value, bytes):
                result += value.decode(charset or 'utf-8', errors='ignore')
            else:
                result += str(value)
        return result
    except Exception:
        return str(s)

def get_email_body(msg):
    body_plain = ""
    body_html = ""
    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            if content_type == "text/plain":
                charset = part.get_content_charset() or 'utf-8'
                try:
                    body_plain += part.get_payload(decode=True).decode(charset, errors='ignore')
                except Exception:
                    pass
            elif content_type == "text/html":
                charset = part.get_content_charset() or 'utf-8'
                try:
                    body_html += part.get_payload(decode=True).decode(charset, errors='ignore')
                except Exception:
                    pass
    else:
        content_type = msg.get_content_type()
        charset = msg.get_content_charset() or 'utf-8'
        try:
            if content_type == "text/html":
                body_html = msg.get_payload(decode=True).decode(charset, errors='ignore')
            else:
                body_plain = msg.get_payload(decode=True).decode(charset, errors='ignore')
        except Exception:
            pass

    if body_plain:
        return body_plain
    if body_html:
        # 简单去除HTML标签
        text = re.sub(r'<[^>]+>', '\n', body_html)
        return text.replace('&nbsp;', ' ')
    return ""

def format_date_str(date_str, current_year):
    """
    将提取的日期字符串(如 "3 20" 或 "320")格式化为 YYYY-MM-DD
    如果文本有空格，优先按空格切分。
    否则按长度推断（3位：1位月+2位日；4位：2位月+2位日）。
    """
    date_str = date_str.strip()
    month = ""
    day = ""
    
    if " " in date_str:
        parts = date_str.split(maxsplit=1)
        month = parts[0]
        day = parts[1]
    else:
        # 兼容没有空格的情况
        if len(date_str) == 3:
            month = date_str[0]
            day = date_str[1:]
        elif len(date_str) == 4:
            month = date_str[0:2]
            day = date_str[2:]
        else:
            return date_str  # 无法解析则原样返回
            
    try:
        # 补齐前导0
        month_int = int(month)
        day_int = int(day)
        return f"{current_year}-{month_int:02d}-{day_int:02d}"
    except ValueError:
        return date_str

def parse_body(body, logger, email_subject, current_year, start_date_obj, end_date_obj, sender=""):
    records = []
    lines = body.splitlines()
            
    # 解析回款记录
    # 重新设计：不再区分单行或表格，也不依赖发件人。
    # 我们采用 finditer 顺序扫描文本。每一条记录的特征为：
    # 1. 日期起：1~2位数字 加上可能存在的空格 再加上 1~2位数字 -> (\d{1,2}\s*\d{1,2})
    # 2. 公司名称：到合同号之前的任意字符 -> (.*?)
    # 3. 合同号：严格限定格式 -> ((?:XS|TDXYX|TDXY)?\d{4}-\d{3,4}[A-Za-z0-9-]*)
    # 4. 项目名称：到金额之前的任意字符 -> (.*?)
    # 5. 金额止：由数字、逗号和小数点组成 -> ([\d,]+(?:\.\d{1,2})?)
    # 6. 可能存在的备注：括号内的内容 -> (?:[（(].*?[)）])?
    
    # 关键点：使用非贪婪匹配 (.*?) 获取公司名和项目名，并依靠金额作为这一条记录的结束边界。
    record_pattern = re.compile(
        r'(\d{1,2}\s*\d{1,2})\s+'                         # group 1: 日期 (如 3 20 或 320)
        r'(.*?)\s*'                                       # group 2: 公司名称
        r'((?:XS|TDXYX|TDXY)?\d{4}-\d{3,4}[A-Za-z0-9-]*)\s*' # group 3: 合同号
        r'(.*?)\s+'                                       # group 4: 项目名称
        r'([\d,]+(?:\.\d{1,2})?)'                         # group 5: 回款金额
        r'\s*(?:[（(].*?[)）])?\s*'                       # 忽略可能的备注
    )
    
    # 为了兼容原先连在一起没有空格的情况 (如 320广州汽车...)
    # 如果日期和公司名紧贴着，或者项目名和金额紧贴着，我们使用一个更包容的正则，但是不包含 \s+ 的强制要求
    fallback_pattern = re.compile(
        r'(\d{1,2}\s*\d{1,2})\s*'
        r'(.*?)\s*'
        r'((?:XS|TDXYX|TDXY)?\d{4}-\d{3,4}[A-Za-z0-9-]*)\s*'
        r'(.*?)\s*'
        r'([\d,]+(?:\.\d{1,2})?)'
        r'\s*(?:[（(].*?[)）])?\s*'
    )

    for line in lines:
        line = line.strip()
        if not line:
            continue
        
        # 忽略汇总行或问候语
        if "总计" in line or "你们好" in line or "发件人" in line or "主题" in line:
            continue
            
        # 尝试在一行中找到所有匹配的回款记录
        matches = list(record_pattern.finditer(line))
        if not matches:
            # 如果严格带空格的没找到，尝试 fallback 模式（可能中间没空格）
            matches = list(fallback_pattern.finditer(line))
            
        if matches:
            for match in matches:
                date_str = match.group(1).strip()
                company = match.group(2).strip()
                contract_no = match.group(3).strip()
                project = match.group(4).strip()
                amount = match.group(5).strip().replace(',', '')
                
                formatted_date = format_date_str(date_str, current_year)
                
                # 校验日期是否在范围内
                try:
                    record_date = datetime.strptime(formatted_date, "%Y-%m-%d").date()
                    if record_date < start_date_obj.date() or record_date > end_date_obj.date():
                        logger.info(f"忽略超期记录 (记录日期: {formatted_date}): {company} {amount}")
                        continue
                except ValueError:
                    pass
                
                records.append({
                    "日期": formatted_date,
                    "公司名称": company,
                    "合同号": contract_no,
                    "项目名称": project,
                    "合同总金额": "",
                    "回款金额": amount,
                    "销售": ""
                })
        else:
            # 记录包含合同号但未完全匹配正则的行，防止漏掉格式异常的回款记录
            if re.search(r'(?:XS|TDXYX|TDXY)?\d{4}-\d{3,4}', line):
                logger.warning(f"可能漏掉的回款记录 (格式不匹配) [邮件: {email_subject}]: {line}")
                
    return records

def get_imap_date(date_obj):
    # IMAP日期格式必须是英文月份 (例如: 01-Apr-2026)
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return f"{date_obj.day:02d}-{months[date_obj.month - 1]}-{date_obj.year}"

def main():
    parser = argparse.ArgumentParser(description="获取企业邮箱回款记录")
    parser.add_argument('--start', type=str, default=datetime.now().strftime("%Y-%m-%d"), help='起始日期 YYYY-MM-DD，默认当天')
    parser.add_argument('--end', type=str, default=datetime.now().strftime("%Y-%m-%d"), help='结束日期 YYYY-MM-DD，默认当天')
    parser.add_argument('--config', type=str, default='email_filter_config.json', help='配置文件路径，默认: email_filter_config.json')
    args = parser.parse_args()

    logger = setup_logging()
    
    # 加载配置文件
    try:
        with open(args.config, 'r', encoding='utf-8') as f:
            config = json.load(f)
    except Exception as e:
        logger.error(f"加载配置文件 {args.config} 失败: {e}")
        return
        
    email_user = config.get("email_user", "")
    email_pass = config.get("email_pass", "")
    imap_server = config.get("imap_server", "imap.qiye.163.com")
    subject_keyword = config.get("subject_keyword", "销售回款")
    allowed_senders = config.get("allowed_senders", [])
    
    if not email_user or not email_pass:
        logger.error("配置文件中缺少邮箱用户名(email_user)或密码(email_pass)")
        return

    logger.info(f"开始执行回款邮件抓取，时间范围: {args.start} 到 {args.end}")
    logger.info(f"主题关键字: {subject_keyword}")
    logger.info(f"允许的发件人: {', '.join(allowed_senders)}")

    try:
        start_date = datetime.strptime(args.start, "%Y-%m-%d")
        end_date = datetime.strptime(args.end, "%Y-%m-%d")
    except ValueError:
        logger.error("日期格式错误，请使用 YYYY-MM-DD 格式")
        return

    try:
        logger.info(f"正在连接到IMAP服务器: {imap_server}...")
        mail = imaplib.IMAP4_SSL(imap_server, 993)
        mail.login(email_user, email_pass)
        logger.info("登录成功！")
    except Exception as e:
        logger.error(f"登录失败: {e}")
        return

    mail.select("inbox")

    # 格式化IMAP搜索日期
    # 放宽IMAP层面的搜索范围(前后各扩展1天)，避免时区导致的边界邮件漏抓
    search_start = start_date - timedelta(days=1)
    search_end = end_date + timedelta(days=2)
    start_imap = get_imap_date(search_start)
    end_imap = get_imap_date(search_end)

    logger.info(f"执行IMAP宽泛日期搜索条件: SINCE {start_imap} BEFORE {end_imap}")
    
    # 移除发件人的 IMAP 级过滤，改在 Python 内存中精确过滤发件人和日期
    # 避免不同IMAP服务器对复杂查询、中文、特殊字符等支持不佳的问题
    status, messages = mail.search(None, 'SINCE', start_imap, 'BEFORE', end_imap)
    if status != "OK":
        logger.error("搜索邮件失败")
        return
        
    email_ids = messages[0].split()
    logger.info(f"按宽泛日期找到 {len(email_ids)} 封邮件，正在本地筛选发件人、精确日期和主题...")

    all_records = []
    filtered_email_count = 0

    from email.utils import parsedate_to_datetime

    for e_id in email_ids:
        # 仅先获取邮件头(BODY.PEEK[HEADER])来过滤，以提高性能，避免拉取不相关的全量邮件内容
        status, msg_data = mail.fetch(e_id, '(BODY.PEEK[HEADER])')
        if status != "OK":
            continue
            
        for response_part in msg_data:
            if isinstance(response_part, tuple):
                msg = email.message_from_bytes(response_part[1])
                subject = decode_str(msg.get("Subject"))
                from_addr = decode_str(msg.get("From"))
                date_str = msg.get("Date")
                
                # 1. 过滤发件人 (如果发件人不在指定的列表中则跳过)
                is_valid_sender = False
                if from_addr:
                    for allowed_sender in allowed_senders:
                        if allowed_sender in from_addr:
                            is_valid_sender = True
                            break
                if not is_valid_sender:
                    continue
                    
                # 2. 过滤主题包含关键字的邮件
                if not subject or subject_keyword not in subject:
                    continue
                    
                # 3. 过滤精确日期 (解析邮件头Date)
                if date_str:
                    try:
                        mail_date = parsedate_to_datetime(date_str)
                        mail_date_obj = mail_date.astimezone().date()
                        if mail_date_obj < start_date.date() or mail_date_obj > end_date.date():
                            continue
                    except Exception as e:
                        logger.warning(f"解析邮件日期失败 {date_str}: {e}")
                
                # 满足条件后，再完整拉取该邮件
                status, full_msg_data = mail.fetch(e_id, '(RFC822)')
                if status == "OK":
                    for full_part in full_msg_data:
                        if isinstance(full_part, tuple):
                            full_msg = email.message_from_bytes(full_part[1])
                            filtered_email_count += 1
                            logger.info(f"处理邮件: [主题] {subject}")
                            
                            # 获取邮件发送的年份，作为回款记录的默认年份
                            current_year = mail_date_obj.year if 'mail_date_obj' in locals() else start_date.year
                            
                            body = get_email_body(full_msg)
                            records = parse_body(body, logger, subject, current_year, start_date, end_date)
                            
                            logger.info(f"该邮件解析出 {len(records)} 条有效回款记录")
                            all_records.extend(records)

    mail.close()
    mail.logout()

    logger.info(f"共过滤出 {filtered_email_count} 封主题包含'{subject_keyword}'的邮件")
    logger.info(f"共提取到 {len(all_records)} 条回款记录")

    if all_records:
        csv_filename = f"回款统计表_{args.start}_{args.end}.csv"
        headers = ["日期", "公司名称", "合同号", "项目名称", "合同总金额", "回款金额", "销售"]
        try:
            # 使用 utf-8-sig 编码，确保Excel打开不乱码
            with open(csv_filename, 'w', newline='', encoding='utf-8-sig') as f:
                writer = csv.DictWriter(f, fieldnames=headers)
                writer.writeheader()
                writer.writerows(all_records)
            logger.info(f"成功导出数据到: {csv_filename}")
        except Exception as e:
            logger.error(f"导出CSV失败: {e}")
    else:
        logger.info("没有提取到任何回款记录，未生成CSV文件。")

if __name__ == "__main__":
    main()
