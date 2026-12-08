package shop;
import java.util.*;

public class Shop extends Store implements Runnable {
    private final List<Item> items = new ArrayList<>();
    private Cart cart;

    public Shop(String name) {
        super(name);
        this.cart = new Cart();
    }

    @Override
    public void run() {
        checkout(cart);
    }

    public <T> Optional<Item> find(String sku) throws NotFound {
        return items.stream().filter(i -> i.sku.equals(sku)).findFirst();
    }

    private double checkout(Cart c) {
        double total = c.total();
        log("checkout " + total);
        return total;
    }

    static void log(String s) { System.out.println(s); }
}

class Cart {
    List<Item> lines;
    double total() { return 0; }
}

record Item(String sku, double price) {}

enum Status { OPEN, CLOSED }
