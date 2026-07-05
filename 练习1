import math

#安全输入函数
def get_number(prompt, data_type=float):

    while True:
        try:
            return data_type(input(prompt))
        except ValueError:
            type_name = "整数" if data_type == int else "数字"
            print(f"bro...你搞什么飞机?\n请输入有效的{type_name}！")

#牛顿法开平方
def sqrt_newton(x, tolerance=1e-10):

    if x < 0:
        return None  # 负数没有实数平方根
    
    if x == 0:
        return 0
    
    guess = x / 2  # 初始猜测
    
    while True:
        next_guess = (guess + x / guess) / 2  # 牛顿迭代公式
        if abs(next_guess - guess) < tolerance:  # 精度够了就停止
            return next_guess
        guess = next_guess

#主程序
while True:
    # 显示菜单
    print('''
╔══════════════════════════════════╗
║           计算器 v2.0            ║
╠══════════════════════════════════╣
║  1. 加法                         ║
║  2. 减法                         ║
║  3. 乘法                         ║
║  4. 除法                         ║
║  5. 整除                         ║
║  6. 取余                         ║
║  7. 幂运算                       ║
║  8. 开平方 (牛顿法)              ║
║  0. 退出                         ║
╚══════════════════════════════════╝
    ''')
    
    # 选择功能（必须是整数）
    a = get_number("请输入功能编号:", int)
    
    # ===== 退出 =====
    if a == 0:
        print("感谢使用，再见！")
        break
    
    # ===== 无效选择 =====
    if a not in range(0, 9):  # 0-8 之外的都是无效
        print("bro...你搞什么飞机?\n请输入 0-8 之间的数字！")
        continue  # 重新显示菜单
    
    # ===== 开平方（单独处理，只需要1个数） =====
    if a == 8:
        b = get_number("请输入要开平方的数字: ", float)
        result = sqrt_newton(b)
        
        if result is None:
            print("bro...你搞什么飞机?   负数没有实数平方根！")
        else:
            print(f"{b}的平方根是: {result:.10f}")
            print(f"(验证: {result:.10f}² = {result**2:.10f})")
        continue  # 算完继续显示菜单
    
    # ===== 二元运算（需要2个数） =====
    if a in [1, 2, 3, 4, 5, 6, 7,114514]:
        print("\n请输入两个数字：")
        b_1 = get_number("第一个数字: ", float)
        b_2 = get_number("第二个数字: ", float)
        
        # 执行运算
        if a == 1:
            result = b_1 + b_2
            symbol = "+"
        elif a == 2:
            result = b_1 - b_2
            symbol = "-"
        elif a == 3:
            result = b_1 * b_2
            symbol = "×"
        elif a == 4:
            if b_2 == 0:
                print("bro...上过学的都知道，除数不能为0！")
                continue
            result = b_1 / b_2
            symbol = "÷"
        elif a == 5:
            if b_2 == 0:
                print("bro...上过学的都知道，除数不能为0！")
                continue
            result = b_1 // b_2
            symbol = "//"
        elif a == 6:
            if b_2 == 0:
                print("bro...上过学的都知道，除数不能为0！")
                continue
            result = b_1 % b_2
            symbol = "%"
        elif a == 7:
            result = b_1 ** b_2
            symbol = "^"

        #显示结果
        if isinstance(result, float) and result.is_integer():
            result_display = int(result)
        else:
            result_display = result
        
        print(f"\n {b_1} {symbol} {b_2} = {result_display}")
        print("=" * 40)
    
    #继续循环，显示菜单

print("\n 程序已安全退出！")
