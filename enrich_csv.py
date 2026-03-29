import csv
import argparse
import requests
import os
import time

def enrich_csv(input_file, api_url="http://127.0.0.1:8080/query_contract"):
    """
    读取 CSV 文件，调用本地 API 补全“合同总金额”和“销售”字段，然后生成新的 CSV 文件。
    """
    if not os.path.exists(input_file):
        print(f"错误: 找不到文件 '{input_file}'")
        return

    # 构造输出文件名
    filename, ext = os.path.splitext(input_file)
    output_file = f"{filename}_补全版{ext}"

    print(f"开始处理: {input_file}")
    print(f"API 地址: {api_url}")

    enriched_rows = []
    headers = []
    success_count = 0
    fail_count = 0

    try:
        with open(input_file, 'r', encoding='utf-8-sig') as f:
            reader = csv.DictReader(f)
            headers = reader.fieldnames
            
            for row in reader:
                contract_no = row.get("合同号", "").strip()
                
                # 如果合同号存在，且我们需要补全的字段目前为空
                if contract_no and (not row.get("合同总金额") or not row.get("销售")):
                    try:
                        # 请求本地 API
                        response = requests.get(
                            api_url, 
                            params={"contract_number": contract_no},
                            timeout=5
                        )
                        
                        if response.status_code == 200:
                            data = response.json()
                            
                            # 检查是否成功检索到合同
                            if data.get("status") == "已成功检索到合同":
                                # 补全数据
                                row["合同总金额"] = data.get("amount", "")
                                row["销售"] = data.get("sales_name", "")
                                success_count += 1
                                print(f"✅ 补全成功 [{contract_no}]: 销售={row['销售']}, 总金额={row['合同总金额']}")
                            else:
                                fail_count += 1
                                print(f"⚠️ 补全失败 [{contract_no}]: {data.get('status')}")
                        else:
                            fail_count += 1
                            print(f"❌ API 请求错误 [{contract_no}]: HTTP {response.status_code}")
                            
                    except requests.exceptions.RequestException as e:
                        fail_count += 1
                        print(f"❌ 网络请求异常 [{contract_no}]: {e}")
                
                enriched_rows.append(row)
                # 稍微加一点延时，防止请求过快打满本地服务 (可选)
                time.sleep(0.05)

    except Exception as e:
        print(f"读取 CSV 文件时发生错误: {e}")
        return

    # 写入新的 CSV 文件
    try:
        with open(output_file, 'w', newline='', encoding='utf-8-sig') as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader()
            writer.writerows(enriched_rows)
            
        print("\n" + "="*40)
        print(f"处理完成！")
        print(f"总计处理: {len(enriched_rows)} 条记录")
        print(f"补全成功: {success_count} 条")
        print(f"补全失败: {fail_count} 条")
        print(f"输出文件: {output_file}")
        print("="*40)
        
    except Exception as e:
        print(f"写入 CSV 文件时发生错误: {e}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="调用本地API补全回款统计表CSV")
    parser.add_argument("input_csv", help="需要补全的 CSV 文件路径，例如: 回款统计表_2026-03-01_2026-03-29.csv")
    parser.add_argument("--api", default="http://127.0.0.1:8080/query_contract", help="API 接口地址 (默认: http://127.0.0.1:8080/query_contract)")
    
    args = parser.parse_args()
    enrich_csv(args.input_csv, args.api)
