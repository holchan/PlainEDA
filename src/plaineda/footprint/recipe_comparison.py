"""Project typed recipe inventories without changing their authored sources."""

from dataclasses import replace

from plaineda.footprint.contacts import NamedFigure, Padstack, padstack_identity


def comparison_recipes(recipes: tuple[Padstack, ...]) -> tuple[Padstack, ...]:
    """Compare keyed recipes and slots, omitting only redundant FLASH aliases."""
    return tuple(
        replace(
            recipe,
            id=padstack_identity(recipe.name),
            pads=tuple(
                replace(pad, flash=None)
                if pad.shape == "FLASH"
                and isinstance(pad.detail, NamedFigure)
                and pad.flash is not None
                and pad.flash.casefold() == pad.detail.master.casefold()
                else pad
                for pad in sorted(
                    recipe.pads, key=lambda pad: (pad.selector.casefold(), pad.category)
                )
            ),
        )
        for recipe in sorted(recipes, key=lambda recipe: recipe.name.casefold())
    )
