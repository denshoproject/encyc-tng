from copy import deepcopy
import json

from django.db import models
from wagtail.admin.panels import FieldPanel
from wagtail.fields import RichTextField, StreamField
from wagtail.models import Page
from wagtail.search import index

from encyclopedia.blocks import DDRObjectBlock
from .blocks import (
    ArticleTextBlock, HeadingBlock, QuoteBlock,
    ImageBlock, VideoBlock, DocumentBlock,
)


class SitePagesIndexPage(Page):
    intro = RichTextField(blank=True)

    content_panels = Page.content_panels + [
        FieldPanel('intro'),
    ]


class SitePage(Page):
    description = StreamField([
            ('paragraph', ArticleTextBlock()),
        ],
        blank=False,
        use_json_field=True,
        help_text='Description should only be one paragraph.',
    )
    body = StreamField([
            ('heading', HeadingBlock()),
            ('paragraph', ArticleTextBlock()),
            ('quote', QuoteBlock()),
            ('imageblock', ImageBlock()),
            ('videoblock', VideoBlock()),
            ('documentblock', DocumentBlock()),
            ('ddrobjectblock', DDRObjectBlock()),
        ],
        blank=True,
        use_json_field=True,
        help_text='BODY HELP TEXT GOES HERE.',
    )

    search_fields = Page.search_fields + [
        index.SearchField('description'),
        index.SearchField('body'),
    ]
    content_panels = Page.content_panels + [
        FieldPanel('description'),
        FieldPanel('body'),
    ]
    promote_panels = []
    settings_panels = []

    parent_page_types = ['wagtailcore.Page', 'info.SitePagesIndexPage']
    subpage_types = []
    template = 'patterns/pages/information_page/information_page.html'

    class Meta:
        verbose_name = "Site Article"
        verbose_name_plural = "Site Articles"

    def save(self, *args, **kwargs):
        DDRObjectBlock.update_ddrobject_embeds(self)
        super(SitePage, self).save(*args, **kwargs)

    def hero(self):
        """For top-of-article components
        templates/patterns/components/hero_split/hero_split.html
        """
        return {
            'title': self.title,
            'type': 'article',
            'introduction': self.description,
            'meta': [],
        }

    def table_of_contents(self, request):
        """For empty table of contents template
        templates/patterns/components/table_of_contents/table_of_contents.html
        """
        return []

    def dump_to_jsonl(self):
        """Dump page.body StreamFields to .jsonl text
        """
        p = self
        blocks = [deepcopy(block) for block in p.body.raw_data]
        [block.pop('id') for block in blocks]
        lines = [json.dumps(block) for block in blocks]
        text = "\n".join(lines)
        return text

"""
title = 'About the Encyclopedia'
import json
from pathlib import Path
from django.utils.text import slugify
page = SitePage.objects.get(title=title)
with Path(f"data/info-pages/{slugify(title)}.jsonl").open('w') as f:
    f.write(page.dump_to_jsonl())
"""
