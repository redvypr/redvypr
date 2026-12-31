"""
Subscriptions of the plots of a device. Several plots can share one device (dashboard): an address
is only unsubscribed if no plot needs it any more, and only if a plot has subscribed it (not the user).
"""


class PlotSubscriptions:
    def __init__(self, device):
        self.device = device

    def set(self, addresses):
        """The addresses this plot needs now."""
        device = self.device
        if device is None or not hasattr(device, 'subscribed_addresses'):
            return
        if not hasattr(device, '_plot_subscriptions'):
            device._plot_subscriptions = {}     # PlotSubscriptions -> addresses
            device._plot_added = []             # addresses subscribed by plots
        device._plot_subscriptions[self] = list(addresses)
        for address in addresses:
            if address not in device.subscribed_addresses:
                device.subscribe_address(address)
                if address not in device._plot_added:
                    device._plot_added.append(address)
        for address in list(device._plot_added):
            if not any(address in needed for needed in device._plot_subscriptions.values()):
                device._plot_added.remove(address)
                if address in device.subscribed_addresses:
                    device.unsubscribe_address(address)

    def clear(self):
        self.set([])
        getattr(self.device, '_plot_subscriptions', {}).pop(self, None)
