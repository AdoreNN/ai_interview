export const codingTasks = [
  {
    title: "Два указателя · сумма пары",
    description: "Дан отсортированный по возрастанию список чисел. Верните True, если два элемента с разными индексами дают в сумме target, и False иначе. Пройдите список за O(n).",
    starter: "def has_pair(nums, target):\n    pass\n",
    setup: "",
    checks: `assert has_pair([1, 2, 4, 7], 6) is True, "2 + 4 = 6"
assert has_pair([-3, 0, 3], 0) is True, "Учтите отрицательные числа"
assert has_pair([4, 4], 8) is True, "Два одинаковых значения на разных индексах подходят"
assert has_pair([1, 3, 5], 7) is False, "Здесь подходящей пары нет"
assert has_pair([4], 8) is False, "Элемент нельзя использовать дважды"
assert has_pair([], 0) is False, "В пустом списке нет пары"`,
    hint: "Поставьте указатели на края. Если сумма мала, сдвиньте левый указатель вправо. Если велика, сдвиньте правый влево.",
  },
  {
    title: "Односвязный список · разворот",
    description: "Разверните односвязный список на месте и верните новый первый узел. Поля узла Node — value и next. Пустой список представлен None.",
    starter: "def reverse(head):\n    pass\n",
    setup: `class Node:
    def __init__(self, value, next=None):
        self.value = value
        self.next = next`,
    checks: `a, b, c = Node(1), Node(2), Node(3)
a.next, b.next = b, c
assert reverse(a) is c, "Последний узел должен стать первым"
assert c.next is b and b.next is a and a.next is None, "Перенаправьте все ссылки next"
single = Node(1)
assert reverse(single) is single and single.next is None, "Один узел сохраняется"
assert reverse(None) is None, "Пустой список остаётся пустым"`,
    hint: "Перед изменением next сохраните следующий узел. Затем направьте next на предыдущий узел и перейдите к сохранённому.",
  },
  {
    title: "Двусвязный список · удаление узла",
    description: "Удалите переданный узел из двусвязного списка и верните его новую голову. Узел Node находится в списке и имеет поля value, prev и next. Обновите связи соседей и обнулите обе ссылки удалённого узла.",
    starter: "def remove(head, node):\n    pass\n",
    setup: `class Node:
    def __init__(self, value):
        self.value = value
        self.prev = self.next = None`,
    checks: `a, b, c = Node(1), Node(2), Node(3)
a.next, b.prev, b.next, c.prev = b, a, c, b
assert remove(a, b) is a, "При удалении из середины голова сохраняется"
assert a.next is c and c.prev is a, "Свяжите обоих соседей"
assert b.prev is None and b.next is None, "Очистите ссылки удалённого узла"
assert remove(a, a) is c and c.prev is None, "У новой головы нет предыдущего узла"
assert remove(c, c) is None, "После удаления единственного узла список пуст"
x, y = Node(4), Node(5)
x.next, y.prev = y, x
assert remove(x, y) is x and x.next is None, "При удалении хвоста обнулите next его соседа"`,
    hint: "Разберите случаи отсутствующего левого и правого соседа. Если левого соседа нет, новым первым узлом становится правый.",
  },
  {
    title: "Сортировка вставками",
    description: "Верните новый список чисел, отсортированный по возрастанию. Реализуйте сортировку вставками вручную и сохраните исходный список.",
    starter: "def insertion_sort(nums):\n    pass\n",
    setup: "",
    checks: `nums = [3, -1, 3, 0]
result = insertion_sort(nums)
assert result == [-1, 0, 3, 3], "Проверьте дубликаты и отрицательные числа"
assert nums == [3, -1, 3, 0] and result is not nums, "Верните новый список"
assert insertion_sort([5, 4, 3, 2, 1]) == [1, 2, 3, 4, 5], "Проверьте обратный порядок"
assert insertion_sort([2]) == [2], "Проверьте список из одного элемента"
assert insertion_sort([]) == [], "Проверьте пустой список"`,
    hint: "Сделайте копию списка. Считайте левую часть отсортированной и сдвигайте вправо элементы, которые больше вставляемого.",
  },
];
