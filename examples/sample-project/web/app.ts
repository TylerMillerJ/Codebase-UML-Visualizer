import { api } from './api'

export interface Todo {
  id: number;
  title: string
  done?: boolean
  toggle(): void
}

enum Filter { All, Active, Done }

export class TodoStore extends BaseStore implements Iterable<Todo> {
  private items: Todo[] = [];
  filter: Filter = Filter.All
  constructor(private name: string) {
    super()
    this.client = new HttpClient()
  }
  add(title: string): Todo {
    const t = makeTodo(title)
    this.items.push(t)
    this.save()
    return t
  }
  async save() {
    await api.post('/todos', this.items)
  }
  handle = (e: Event) => {
    this.add('x')
  }
}

function makeTodo(title: string): Todo {
  return { id: Date.now(), title, toggle() { console.log('t') } }
}

const double = (x: number) => x * 2

export default function App() {
  const store = new TodoStore('main')
  const onClick = () => {
    store.add('hello')
  }
  return render(store)
}
render(App())
