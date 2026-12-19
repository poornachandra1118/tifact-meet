

try:
    print('try block')
    try:
        print('try try block')
    except:
        print('try except block')
    else:
        print('try else block')
    finally:
        print('try finally block')
except:
    print('except block')
    try:
        print('except try block')
    except:
        print('except except block')
    else:
        print('except else block')
    finally:
        print('except finally block')
else:
    print('else block')
    try:
        print('else try block')
    except:
        print('else except block')
    else:
        print('else else block')
    finally:
        print('else finally block')
finally:
    print('finally block')
    try:
        print('finally try block')
    except:
        print('finally except block')
    else:
        print('finally else block')
    finally:
        print('finally finally block')