import { rpc } from "@web/core/network/rpc";
import { registry } from "@web/core/registry";
import { Interaction } from "@web/public/interaction";

/**
 * My Account > Containers > Book: the price of each move, as its job would
 * be priced now (the customer's vendor's rates, else ours, plus the markup),
 * updated as the customer fills the form in.
 */
export class FreightBookingEstimate extends Interaction {
    static selector = "form.o_freight_booking_form";
    dynamicContent = {
        _root: { "t-on-change": this.update },
    };

    setup() {
        this.box = this.el.querySelector(".o_freight_estimate");
    }

    start() {
        this.update();
    }

    async update() {
        if (!this.box) {
            return;
        }
        const params = Object.fromEntries(new FormData(this.el).entries());
        delete params.csrf_token;
        const result = await this.waitFor(rpc("/my/freight/containers/estimate", params));
        this.render(result);
    }

    render(result) {
        this.box.replaceChildren();
        if (!result.ready) {
            this.box.textContent = "Choose the container type to see the price.";
            return;
        }
        const title = document.createElement("strong");
        title.textContent = "Estimated price (before GST)";
        this.box.append(title);
        const list = document.createElement("ul");
        list.className = "mb-1";
        for (const move of result.moves) {
            const item = document.createElement("li");
            item.textContent = `${move.label}: ${move.amount || "we will quote it (no rate for this site)"}`;
            list.append(item);
        }
        this.box.append(list);
        const note = document.createElement("div");
        note.className = "small text-muted";
        note.textContent = "As we charge it today. FAF and congestion are added on your monthly invoice.";
        this.box.append(note);
    }
}

registry.category("public.interactions").add("aveenix_freight.booking_estimate", FreightBookingEstimate);
